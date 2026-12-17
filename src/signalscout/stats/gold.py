"""Gold layer: one row per (case, ingredient, PT) for suspect drugs; case outcomes and features."""
from __future__ import annotations

import duckdb

from signalscout.config import db_path, get_logger, settings

log = get_logger(__name__)

SQL = """
-- reports listing an implausible number of suspect drugs (e.g. one patient's full drug
-- history filed as suspect by every manufacturer) swamp disproportionality; exclude them
-- and keep the list for audit.
CREATE OR REPLACE TABLE gold_excluded_reports AS
WITH nd AS (SELECT primaryid, COUNT(DISTINCT clean_name) n_suspect FROM silver_drug
            WHERE role_cod IN ('PS','SS') GROUP BY 1),
     np AS (SELECT primaryid, COUNT(*) n_pt FROM silver_reac GROUP BY 1)
SELECT primaryid, n_suspect, n_pt,
       CASE WHEN n_suspect > {max_suspect} THEN 'too_many_suspect_drugs'
            ELSE 'polypharmacy_polysymptom_cluster' END AS reason
FROM nd JOIN np USING (primaryid)
WHERE n_suspect > {max_suspect} OR (n_suspect >= {cluster_drugs} AND n_pt >= {cluster_pts});

CREATE OR REPLACE TABLE gold_case_drug_event AS
SELECT DISTINCT d.primaryid, m.ingredient, r.pt, dm.src_quarter, dm.lawyer_flag
FROM silver_drug d
JOIN drug_map m ON m.raw_name = d.clean_name
JOIN silver_reac r USING (primaryid)
JOIN silver_demo dm USING (primaryid)
WHERE d.role_cod IN ('PS','SS') AND m.ingredient IS NOT NULL
  AND d.primaryid NOT IN (SELECT primaryid FROM gold_excluded_reports);

CREATE OR REPLACE TABLE gold_case_outcome AS
SELECT s.primaryid,
       bool_or(o.outc_cod IN ('DE','LT','HO','DS','CA','RI')) IS TRUE AS serious,
       bool_or(o.outc_cod = 'DE') IS TRUE AS fatal
FROM silver_demo s LEFT JOIN silver_outc o USING (primaryid)
GROUP BY 1;

-- per (case, ingredient) features: dechallenge/rechallenge and time-to-onset
CREATE OR REPLACE TABLE gold_case_features AS
SELECT d.primaryid, m.ingredient, any_value(dm.age_years) AS age_years, any_value(dm.sex) AS sex,
       any_value(dm.occr_country) AS country,
       max(CASE WHEN d.dechal = 'Y' THEN 1 ELSE 0 END) = 1 AS dechal_pos,
       max(CASE WHEN d.rechal = 'Y' THEN 1 ELSE 0 END) = 1 AS rechal_pos,
       min(CASE WHEN dm.event_dt_precision = 'day' AND t.start_dt_precision = 'day'
                THEN date_diff('day', t.start_dt_date, dm.event_dt_date) END) AS tto_days
FROM silver_drug d
JOIN drug_map m ON m.raw_name = d.clean_name
JOIN silver_demo dm USING (primaryid)
LEFT JOIN silver_ther t ON t.primaryid = d.primaryid AND t.drug_seq = d.drug_seq
WHERE d.role_cod IN ('PS','SS') AND m.ingredient IS NOT NULL
GROUP BY 1, 2;

-- indication terms per ingredient (for the indication-bias filter)
CREATE OR REPLACE TABLE gold_drug_indication AS
SELECT m.ingredient, i.indi_pt, COUNT(DISTINCT i.primaryid) AS n
FROM silver_indi i
JOIN silver_drug d ON d.primaryid = i.primaryid AND d.drug_seq = i.drug_seq
JOIN drug_map m ON m.raw_name = d.clean_name
WHERE d.role_cod IN ('PS','SS')
GROUP BY 1, 2;

-- cumulative 2x2 tables per quarter: needed for the IC trend / "new signal" check
CREATE OR REPLACE TABLE gold_contingency_by_quarter AS
WITH qs AS (SELECT DISTINCT src_quarter AS q FROM gold_case_drug_event),
cum AS (SELECT q.q, g.* FROM qs q JOIN gold_case_drug_event g ON g.src_quarter <= q.q),
N AS (SELECT q, COUNT(DISTINCT primaryid) n FROM cum GROUP BY 1),
drug_tot AS (SELECT q, ingredient, COUNT(DISTINCT primaryid) nd FROM cum GROUP BY 1, 2),
event_tot AS (SELECT q, pt, COUNT(DISTINCT primaryid) ne FROM cum GROUP BY 1, 2),
pair AS (SELECT q, ingredient, pt, COUNT(DISTINCT primaryid) a,
                AVG(lawyer_flag::INT) AS lawyer_share FROM cum GROUP BY 1, 2, 3 HAVING a >= 3)
SELECT p.q AS through_quarter, p.ingredient, p.pt, p.a, nd - p.a AS b, ne - p.a AS c,
       n - nd - ne + p.a AS d, p.lawyer_share
FROM pair p JOIN drug_tot USING (q, ingredient) JOIN event_tot USING (q, pt) JOIN N USING (q);
"""


def run() -> None:
    con = duckdb.connect(str(db_path()))
    cfg = settings()["signals"]
    sql = (SQL.replace("{max_suspect}", str(int(cfg["max_suspect_drugs"])))
              .replace("{cluster_drugs}", str(int(cfg["cluster_min_suspect_drugs"])))
              .replace("{cluster_pts}", str(int(cfg["cluster_min_pts"]))))
    for stmt in [s for s in sql.split(";\n") if s.strip()]:
        con.execute(stmt)
    for t in ["gold_excluded_reports", "gold_case_drug_event", "gold_case_outcome", "gold_case_features",
              "gold_contingency_by_quarter"]:
        log.info(f"{t} rows={con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]}")
    con.close()


if __name__ == "__main__":
    run()
