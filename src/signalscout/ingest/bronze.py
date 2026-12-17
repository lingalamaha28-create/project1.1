"""Bronze layer: load raw $-delimited FAERS files as text, with drift, row-count and reject checks."""
from __future__ import annotations

import glob
import itertools
import re
from pathlib import Path

import duckdb

from signalscout.config import data_dir, db_path, get_logger, settings

log = get_logger(__name__)
TABLES = ["DEMO", "DRUG", "REAC", "OUTC", "THER", "INDI", "RPSR"]
Q_RE = re.compile(r"(\d{2})Q(\d)", re.IGNORECASE)


def quarter_of(path: str) -> str:
    m = Q_RE.search(Path(path).name)
    return f"20{m.group(1)}Q{m.group(2)}" if m else "UNKNOWN"


def table_files(raw: Path, tbl: str, quarters: list[str]) -> list[str]:
    files = []
    for q in quarters:
        files += [f for f in glob.glob(str(raw / q / "**" / "*.txt"), recursive=True)
                  if Path(f).name.upper().startswith(tbl) and "DELETE" not in f.upper()]
    return sorted(files)


def deleted_files(raw: Path, quarters: list[str]) -> list[str]:
    out = []
    for q in quarters:
        out += [f for f in glob.glob(str(raw / q / "**" / "*.txt"), recursive=True)
                if "DELETE" in f.upper()]
    return sorted(out)


def load_table(con: duckdb.DuckDBPyConnection, tbl: str, files: list[str]) -> None:
    """Load each quarter's file separately (so rejects can be captured), then union by name."""
    t = tbl.lower()
    con.execute(f"""CREATE OR REPLACE TABLE rejects_{t}
                    (src_file VARCHAR, line BIGINT, error_type VARCHAR, error_message VARCHAR,
                     csv_line VARCHAR)""")
    parts = []
    for i, f in enumerate(files):
        part = f"_bronze_{t}_{i}"
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE {part} AS
            SELECT *, '{quarter_of(f)}' AS src_quarter, '{Path(f).name}' AS src_file
            FROM read_csv('{f}', delim='$', header=true, all_varchar=true, quote='', escape='',
                          ignore_errors=true, store_rejects=true, null_padding=true,
                          encoding='latin-1')""")
        con.execute(f"""INSERT INTO rejects_{t}
                        SELECT '{Path(f).name}', line, error_type, error_message, csv_line
                        FROM reject_errors""")
        parts.append(part)
    union = " UNION ALL BY NAME ".join(f"SELECT * FROM {p}" for p in parts)
    con.execute(f"CREATE OR REPLACE TABLE bronze_{t} AS {union}")
    for p in parts:
        con.execute(f"DROP TABLE {p}")


def schema_drift(con, tbl: str, files: list[str], key_cols: list[str]) -> list[dict]:
    """Log columns per quarter; fail loudly if a key column disappears."""
    report, prev = [], None
    for f in files:
        cols = {c[0].lower() for c in con.execute(
            f"SELECT * FROM read_csv('{f}', delim='$', header=true, all_varchar=true, "
            f"quote='', escape='', encoding='latin-1') LIMIT 0").description}
        missing = [k for k in key_cols if k not in cols]
        if missing:
            raise RuntimeError(f"{tbl} {quarter_of(f)} is missing key columns {missing}")
        if prev is not None:
            added, dropped = sorted(cols - prev), sorted(prev - cols)
            if added or dropped:
                log.warning(f"schema drift {tbl} {quarter_of(f)} added={added} dropped={dropped}")
            report.append({"table": tbl, "quarter": quarter_of(f),
                           "added": ",".join(added), "dropped": ",".join(dropped)})
        prev = cols
    return report


def row_count_check(con, tbl: str, max_drop: float) -> list[tuple]:
    rows = con.execute(f"""SELECT src_quarter, COUNT(*) FROM bronze_{tbl.lower()}
                           GROUP BY 1 ORDER BY 1""").fetchall()
    for (q0, n0), (q1, n1) in itertools.pairwise(rows):
        if n1 < n0 * (1 - max_drop):
            raise RuntimeError(f"{tbl}: {q1} has {n1} rows vs {n0} in {q0} (>{max_drop:.0%} drop)")
    return rows


def run() -> None:
    cfg = settings()["faers"]
    raw = data_dir() / "raw"
    quarters = [q.upper() for q in cfg["quarters"]]
    con = duckdb.connect(str(db_path()))
    con.execute("""CREATE TABLE IF NOT EXISTS audit_bronze_counts
                   (table_name VARCHAR, src_quarter VARCHAR, n_rows BIGINT, n_rejects BIGINT,
                    loaded_at TIMESTAMP DEFAULT current_timestamp)""")
    drift = []
    for tbl in TABLES:
        files = table_files(raw, tbl, quarters)
        if not files:
            raise RuntimeError(f"no {tbl} files found for {quarters}")
        drift += schema_drift(con, tbl, files, cfg["key_columns"][tbl])
        load_table(con, tbl, files)
        counts = row_count_check(con, tbl, cfg["row_drop_alert"])
        for q, n in counts:
            n_rej = con.execute(f"SELECT COUNT(*) FROM rejects_{tbl.lower()} WHERE src_file ILIKE ?",
                                [f"%{q[2:4]}Q{q[-1]}%"]).fetchone()[0]
            con.execute("DELETE FROM audit_bronze_counts WHERE table_name=? AND src_quarter=?",
                        [tbl, q])
            con.execute("INSERT INTO audit_bronze_counts (table_name, src_quarter, n_rows, n_rejects)"
                        " VALUES (?,?,?,?)", [tbl, q, n, n_rej])
        n_rej = con.execute(f"SELECT COUNT(*) FROM rejects_{tbl.lower()}").fetchone()[0]
        log.info(f"bronze_{tbl.lower()} rows={sum(n for _, n in counts)} rejects={n_rej}")
    # deleted case lists (single column of caseids, no header in most quarters)
    dfiles = deleted_files(raw, quarters)
    if dfiles:
        file_list = ", ".join(f"'{f}'" for f in dfiles)
        con.execute(f"""CREATE OR REPLACE TABLE bronze_deleted AS
            SELECT DISTINCT trim(column0) AS caseid FROM read_csv([{file_list}], header=false,
                   columns={{'column0':'VARCHAR'}}, delim='$') WHERE regexp_matches(trim(column0), '^\\d+$')""")
    else:
        con.execute("CREATE OR REPLACE TABLE bronze_deleted (caseid VARCHAR)")
    import pandas as pd
    con.register("drift_df", pd.DataFrame(drift, columns=["table", "quarter", "added", "dropped"]))
    con.execute("CREATE OR REPLACE TABLE audit_schema_drift AS SELECT * FROM drift_df")
    con.close()


if __name__ == "__main__":
    run()
