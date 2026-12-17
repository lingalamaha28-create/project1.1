"""Silver layer: deduplicate cases, remove FDA-deleted cases, clean demographics, dates,
drug names and reaction terms. All logic is SQL so it ports to Databricks unchanged."""
from __future__ import annotations

import duckdb

from signalscout.config import db_path, get_logger

log = get_logger(__name__)

# YYYYMMDD / YYYYMM / YYYY -> DATE plus precision column
def _date(col: str) -> str:
    return f"""
      CASE WHEN regexp_matches({col}, '^\\d{{8}}$') THEN TRY_STRPTIME({col}, '%Y%m%d')::DATE
           WHEN regexp_matches({col}, '^\\d{{6}}$') THEN TRY_STRPTIME({col} || '01', '%Y%m%d')::DATE
           WHEN regexp_matches({col}, '^\\d{{4}}$') THEN TRY_STRPTIME({col} || '0101', '%Y%m%d')::DATE
      END AS {col}_date,
      CASE WHEN regexp_matches({col}, '^\\d{{8}}$') THEN 'day'
           WHEN regexp_matches({col}, '^\\d{{6}}$') THEN 'month'
           WHEN regexp_matches({col}, '^\\d{{4}}$') THEN 'year' END AS {col}_precision"""


# strength / dose-form noise stripped from drug names (documented, see README)
FORM_WORDS = ("TABLETS?|TABS?|CAPSULES?|CAPS?|INJECTION|INJECTABLE|SOLUTION|SUSPENSION|PEN|"
              "PREFILLED|SYRINGE|ORAL|TOPICAL|CREAM|OINTMENT|GEL|PATCH|EXTENDED[- ]RELEASE|"
              "DELAYED[- ]RELEASE|FILM[- ]COATED|HYDROCHLORIDE|HCL|SODIUM|POTASSIUM|ER|XR|SR|DR")

SQL = f"""
CREATE OR REPLACE TABLE silver_demo AS
WITH ranked AS (
  SELECT *, ROW_NUMBER() OVER (
      PARTITION BY caseid
      ORDER BY TRY_CAST(caseversion AS INT) DESC NULLS LAST, fda_dt DESC NULLS LAST,
               TRY_CAST(primaryid AS BIGINT) DESC) AS rn
  FROM bronze_demo
  WHERE caseid IS NOT NULL)
SELECT primaryid, caseid, TRY_CAST(caseversion AS INT) AS caseversion, src_quarter,
       {_date('fda_dt')}, {_date('event_dt')}, {_date('init_fda_dt')},
       CASE upper(age_cod)
         WHEN 'YR'  THEN TRY_CAST(age AS DOUBLE)
         WHEN 'DEC' THEN TRY_CAST(age AS DOUBLE) * 10
         WHEN 'MON' THEN TRY_CAST(age AS DOUBLE) / 12
         WHEN 'WK'  THEN TRY_CAST(age AS DOUBLE) / 52.1775
         WHEN 'DY'  THEN TRY_CAST(age AS DOUBLE) / 365.25
         WHEN 'HR'  THEN TRY_CAST(age AS DOUBLE) / 8766
       END AS age_raw_years,
       CASE WHEN upper(sex) IN ('M','F') THEN upper(sex) END AS sex,
       upper(occp_cod) AS occp_cod, upper(occp_cod) = 'LW' AS lawyer_flag,
       upper(rept_cod) AS rept_cod, occr_country, reporter_country
FROM ranked
WHERE rn = 1 AND caseid NOT IN (SELECT caseid FROM bronze_deleted);

CREATE OR REPLACE TABLE silver_demo AS
SELECT * EXCLUDE (age_raw_years),
       CASE WHEN age_raw_years BETWEEN 0 AND 120 THEN round(age_raw_years, 2) END AS age_years
FROM silver_demo;

CREATE OR REPLACE TABLE silver_drug AS
SELECT d.primaryid, d.caseid, TRY_CAST(d.drug_seq AS INT) AS drug_seq, upper(d.role_cod) AS role_cod,
       d.drugname, d.prod_ai, upper(d.dechal) AS dechal, upper(d.rechal) AS rechal, d.route,
       trim(regexp_replace(regexp_replace(regexp_replace(
           upper(coalesce(nullif(trim(d.prod_ai), ''), d.drugname)),
           '\\(.*?\\)|\\d+(\\.\\d+)?\\s?(MG|MCG|UG|G|ML|IU|UNITS?|%)(/\\s?\\w+)?', ' ', 'g'),
           '\\b({FORM_WORDS})\\b', ' ', 'g'),
           '[^A-Z0-9;,/ -]|\\s+', ' ', 'g')) AS clean_name
FROM bronze_drug d SEMI JOIN silver_demo s USING (primaryid);

CREATE OR REPLACE TABLE silver_drug AS
SELECT * EXCLUDE (clean_name), nullif(trim(regexp_replace(clean_name, '\\s+', ' ', 'g'), ' .,;-'), '') AS clean_name
FROM silver_drug;

CREATE OR REPLACE TABLE silver_reac AS
SELECT DISTINCT r.primaryid, upper(left(trim(r.pt),1)) || lower(substr(trim(r.pt),2)) AS pt
FROM bronze_reac r SEMI JOIN silver_demo s USING (primaryid)
WHERE nullif(trim(r.pt), '') IS NOT NULL;

CREATE OR REPLACE TABLE silver_outc AS
SELECT DISTINCT o.primaryid, upper(trim(o.outc_cod)) AS outc_cod
FROM bronze_outc o SEMI JOIN silver_demo s USING (primaryid);

CREATE OR REPLACE TABLE silver_indi AS
SELECT DISTINCT i.primaryid, TRY_CAST(i.indi_drug_seq AS INT) AS drug_seq,
       upper(left(trim(i.indi_pt),1)) || lower(substr(trim(i.indi_pt),2)) AS indi_pt
FROM bronze_indi i SEMI JOIN silver_demo s USING (primaryid)
WHERE nullif(trim(i.indi_pt), '') IS NOT NULL;

CREATE OR REPLACE TABLE silver_ther AS
SELECT t.primaryid, TRY_CAST(t.dsg_drug_seq AS INT) AS drug_seq, {_date('start_dt')}, {_date('end_dt')}
FROM bronze_ther t SEMI JOIN silver_demo s USING (primaryid);
"""


def run() -> None:
    con = duckdb.connect(str(db_path()))
    for stmt in [s for s in SQL.split(";\n") if s.strip()]:
        con.execute(stmt)
    for t in ["silver_demo", "silver_drug", "silver_reac", "silver_outc", "silver_indi", "silver_ther"]:
        log.info(f"{t} rows={con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]}")
    con.close()


if __name__ == "__main__":
    run()
