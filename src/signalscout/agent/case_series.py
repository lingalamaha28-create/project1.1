"""Case series summary for a drug-event pair. SQL only, no LLM: these numbers are facts the
memo must reproduce exactly (the verifier checks them)."""
from __future__ import annotations

import duckdb


def case_series(con: duckdb.DuckDBPyConnection, ingredient: str, pt: str) -> dict:
    base = """WITH cases AS (SELECT DISTINCT primaryid FROM gold_case_drug_event
                             WHERE ingredient = $ing AND pt = $pt)"""
    p = {"ing": ingredient, "pt": pt}
    row = con.execute(base + """
        SELECT COUNT(*) n,
               ROUND(100 * AVG(o.serious::INT), 1) pct_serious,
               ROUND(100 * AVG(o.fatal::INT), 1) pct_fatal,
               ROUND(MEDIAN(f.age_years), 1) median_age,
               ROUND(100 * AVG(CASE f.sex WHEN 'F' THEN 1 WHEN 'M' THEN 0 END), 1) pct_female,
               MEDIAN(CASE WHEN f.tto_days BETWEEN 0 AND 3650 THEN f.tto_days END) median_tto_days,
               COUNT(CASE WHEN f.tto_days BETWEEN 0 AND 3650 THEN 1 END) n_with_tto,
               SUM(f.dechal_pos::INT) n_dechal_pos, SUM(f.rechal_pos::INT) n_rechal_pos
        FROM cases c JOIN gold_case_outcome o USING (primaryid)
        LEFT JOIN gold_case_features f ON f.primaryid = c.primaryid AND f.ingredient = $ing""",
        p).fetchone()
    keys = ["n_cases", "pct_serious", "pct_fatal", "median_age", "pct_female", "median_tto_days",
            "n_with_tto", "n_dechal_pos", "n_rechal_pos"]
    out = {k: (float(v) if v is not None and not isinstance(v, int) else v) for k, v in zip(keys, row)}
    out["top_countries"] = [{"country": c, "n": n} for c, n in con.execute(base + """
        SELECT f.country, COUNT(*) n FROM cases JOIN gold_case_features f USING (primaryid)
        WHERE f.ingredient = $ing AND f.country IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 5""", p).fetchall()]
    out["top_co_drugs"] = [{"ingredient": i, "n": n} for i, n in con.execute(base + """
        SELECT g.ingredient, COUNT(DISTINCT g.primaryid) n FROM cases
        JOIN gold_case_drug_event g USING (primaryid)
        WHERE g.ingredient <> $ing AND g.pt = $pt GROUP BY 1 ORDER BY 2 DESC LIMIT 5""", p).fetchall()]
    out["by_quarter"] = [{"quarter": q, "n": n} for q, n in con.execute(base + """
        SELECT d.src_quarter, COUNT(*) FROM cases JOIN silver_demo d USING (primaryid)
        GROUP BY 1 ORDER BY 1""", p).fetchall()]
    return out
