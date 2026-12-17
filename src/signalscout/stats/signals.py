"""Disproportionality statistics (PRR, ROR, IC) and signal flagging with bias filters."""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd

from signalscout.config import db_path, get_logger, settings

log = get_logger(__name__)


def disproportionality(df: pd.DataFrame) -> pd.DataFrame:
    """Vectorized PRR (+Yates chi2), ROR (+95% CI) and IC (Norén shrinkage approximation).
    Zero cells give NaN/inf-free results: they are replaced with NaN instead of crashing."""
    df = df.copy()
    a, b, c, d = (df[k].astype(float) for k in "abcd")
    n = a + b + c + d
    with np.errstate(divide="ignore", invalid="ignore"):
        prr = (a / (a + b)) / (c / (c + d))
        chi2 = n * ((a * d - b * c).abs() - n / 2) ** 2 / ((a + b) * (c + d) * (a + c) * (b + d))
        ror = (a * d) / (b * c)
        se = np.sqrt(1 / a + 1 / b + 1 / c + 1 / d)
        ror_lo = np.exp(np.log(ror) - 1.96 * se)
        ror_hi = np.exp(np.log(ror) + 1.96 * se)
    E = (a + b) * (a + c) / n
    ic = np.log2((a + 0.5) / (E + 0.5))
    ic025 = ic - 3.3 * (a + 0.5) ** -0.5 - 2 * (a + 0.5) ** -1.5
    for k, v in {"prr": prr, "chi2": chi2, "ror": ror, "ror_lo": ror_lo, "ror_hi": ror_hi,
                     "expected": E, "ic": ic, "ic025": ic025}.items():
        df[k] = v.replace([np.inf, -np.inf], np.nan)
    return df


def flag(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    df = df.copy()
    df["sig_evans"] = (df.a >= cfg["min_cases"]) & (df.prr >= cfg["evans"]["prr"]) & (df.chi2 >= cfg["evans"]["chi2"])
    df["sig_ror"] = df.ror_lo > cfg["ror_lo"]
    df["sig_ic"] = df.ic025 > cfg["ic025"]
    df["n_methods"] = df[["sig_evans", "sig_ror", "sig_ic"]].sum(axis=1)
    df["is_signal"] = (df.a >= cfg["min_cases"]) & (df.n_methods >= cfg["min_methods"])
    return df


def run() -> None:
    cfg = settings()["signals"]
    con = duckdb.connect(str(db_path()))
    by_q = con.execute("SELECT * FROM gold_contingency_by_quarter").df()
    by_q = flag(disproportionality(by_q), cfg)
    latest = by_q.through_quarter.max()
    quarters = sorted(by_q.through_quarter.unique())

    # IC trend: ic025 per cumulative quarter; "new" when it crossed 0 in the latest quarter
    trend = by_q.pivot_table(index=["ingredient", "pt"], columns="through_quarter",
                             values="ic025").reindex(columns=quarters)
    cur = by_q[by_q.through_quarter == latest].set_index(["ingredient", "pt"])
    cur["ic025_trend"] = trend.loc[cur.index].apply(lambda r: [None if pd.isna(x) else round(float(x), 3) for x in r], axis=1)
    prev_q = quarters[-2] if len(quarters) > 1 else None
    prev_ic = trend[prev_q] if prev_q else pd.Series(dtype=float)
    cur["new_signal"] = cur.sig_ic & (prev_ic.reindex(cur.index).fillna(-1) <= 0)
    first, last4 = trend.iloc[:, max(0, len(quarters) - 4)], trend.iloc[:, -1]
    cur["ic025_slope"] = (last4 - first).reindex(cur.index)

    # bias filters
    indi = con.execute("SELECT ingredient, indi_pt AS pt FROM gold_drug_indication WHERE n >= 3").df()
    indi["indication_confounded"] = True
    cur = cur.reset_index().merge(indi, on=["ingredient", "pt"], how="left")
    cur["indication_confounded"] = cur["indication_confounded"].fillna(False).astype(bool)
    cur["lawyer_flagged"] = cur.lawyer_share > cfg["lawyer_share_max"]

    # seriousness share per pair
    ser = con.execute("""
        SELECT g.ingredient, g.pt, AVG(o.serious::INT) AS serious_share, AVG(o.fatal::INT) AS fatal_share
        FROM gold_case_drug_event g JOIN gold_case_outcome o USING (primaryid) GROUP BY 1, 2""").df()
    cur = cur.merge(ser, on=["ingredient", "pt"], how="left")

    con.register("sig_df", cur)
    con.execute("CREATE OR REPLACE TABLE gold_signals AS SELECT * FROM sig_df")
    con.register("byq_df", by_q[["through_quarter", "ingredient", "pt", "a", "prr", "ror_lo", "ic", "ic025", "is_signal"]])
    con.execute("CREATE OR REPLACE TABLE gold_signal_history AS SELECT * FROM byq_df")
    log.info(f"pairs={len(cur)} signals={int(cur.is_signal.sum())} new={int((cur.is_signal & cur.new_signal).sum())} through={latest}")
    con.close()


if __name__ == "__main__":
    run()
