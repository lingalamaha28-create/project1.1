import duckdb

from signalscout import config
from signalscout.clean import silver
from signalscout.ingest import bronze
from signalscout.stats import gold, signals


def _stub_drug_map(con):
    con.execute("""CREATE OR REPLACE TABLE drug_map AS
                   SELECT DISTINCT clean_name AS raw_name, split_part(clean_name, ' ', 1) AS ingredient,
                          'stub' AS method, 100.0 AS score, NULL AS rxcui FROM silver_drug""")


def test_end_to_end(pipeline_env):
    bronze.run()
    silver.run()
    con = duckdb.connect(str(config.db_path()))
    _stub_drug_map(con)
    # --- data quality checks (PDF phase 3f) ---
    assert con.execute("SELECT COUNT(*) = COUNT(DISTINCT primaryid) FROM silver_demo").fetchone()[0]
    assert con.execute("SELECT COUNT(*) FROM silver_reac r ANTI JOIN silver_demo USING (primaryid)").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM silver_drug d ANTI JOIN silver_demo USING (primaryid)").fetchone()[0] == 0
    share = con.execute("""SELECT AVG(has::INT) FROM (SELECT s.primaryid, bool_or(d.role_cod IN ('PS','SS')) has
                       FROM silver_demo s LEFT JOIN silver_drug d USING (primaryid) GROUP BY 1)""").fetchone()[0]
    assert share > 0.95
    assert con.execute("SELECT COUNT(*) FROM silver_demo WHERE fda_dt_date > current_date").fetchone()[0] == 0
    # deleted cases removed; strength/form stripped from names
    assert con.execute("SELECT COUNT(*) FROM silver_demo WHERE caseid IN ('1000','2000')").fetchone()[0] == 0
    assert "DRUGX" in {r[0] for r in con.execute("SELECT DISTINCT clean_name FROM silver_drug").fetchall()}
    con.close()
    gold.run()
    signals.run()
    con = duckdb.connect(str(config.db_path()))
    top = con.execute("""SELECT ingredient, pt FROM gold_signals WHERE is_signal
                     ORDER BY ic025 DESC LIMIT 1""").fetchone()
    assert top == ("DRUGX", "Pancreatitis")
    con.close()
