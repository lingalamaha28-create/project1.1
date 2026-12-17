"""Map cleaned FAERS drug strings to RxNorm ingredients via NLM RxNav.

Order: exact/normalized RxNorm match -> approximateTerm (score-gated). Every lookup is
cached in DuckDB (rxnav_cache) so reruns are free and repeatable. Combination products are
kept as one entity whose ingredients are sorted and joined with '; ' (config drug_map.combination_rule).
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import duckdb
import requests
from tenacity import RetryError, retry, stop_after_attempt, wait_exponential

from signalscout.config import db_path, get_logger, settings

log = get_logger(__name__)
BASE = "https://rxnav.nlm.nih.gov/REST"
MIN_APPROX_SCORE = 8.0   # RxNav approximateTerm score gate; below this we return no match


class RateLimiter:
    """Simple token bucket shared across threads."""
    def __init__(self, rps: float):
        self.interval, self.lock, self.next = 1.0 / rps, threading.Lock(), time.monotonic()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            if self.next > now:
                time.sleep(self.next - now)
            self.next = max(now, self.next) + self.interval


_limiter: RateLimiter | None = None
_session = requests.Session()


@retry(stop=stop_after_attempt(5), wait=wait_exponential(min=1, max=30))
def _get(path: str, **params) -> dict:
    _limiter.wait()
    r = _session.get(f"{BASE}/{path}", params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def _ingredients(rxcui: str) -> list[str]:
    rel = _get(f"rxcui/{rxcui}/related.json", tty="IN")
    groups = rel.get("relatedGroup", {}).get("conceptGroup", []) or []
    names = {c["name"].upper() for g in groups for c in g.get("conceptProperties", []) or []}
    return sorted(names)


def lookup(name: str) -> dict:
    exact = _get("rxcui.json", name=name, search=2).get("idGroup", {}).get("rxnormId")
    if exact:
        ings = _ingredients(exact[0])
        if ings:
            return {"ingredient": "; ".join(ings), "method": "rxnorm_normalized", "score": 100.0,
                    "rxcui": exact[0]}
    cands = _get("approximateTerm.json", term=name, maxEntries=1).get(
        "approximateGroup", {}).get("candidate", []) or []
    if cands:
        score = float(cands[0].get("score", 0))
        if score >= MIN_APPROX_SCORE:
            ings = _ingredients(cands[0]["rxcui"])
            if ings:
                return {"ingredient": "; ".join(ings), "method": "rxnorm_approx", "score": score,
                        "rxcui": cands[0]["rxcui"]}
    return {"ingredient": None, "method": "unmapped", "score": 0.0, "rxcui": None}


def run(top_n: int | None = None) -> None:
    global _limiter
    cfg = settings()["drug_map"]
    top_n = top_n or cfg["top_n_names"]
    _limiter = RateLimiter(cfg["rxnav_rps"])
    con = duckdb.connect(str(db_path()))
    con.execute("""CREATE TABLE IF NOT EXISTS rxnav_cache
                   (raw_name VARCHAR PRIMARY KEY, result JSON, fetched_at TIMESTAMP DEFAULT current_timestamp)""")
    names = [r[0] for r in con.execute(f"""
        SELECT clean_name FROM silver_drug
        WHERE clean_name IS NOT NULL AND role_cod IN ('PS','SS')
        GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT {int(top_n)}""").fetchall()]
    cached = {r[0] for r in con.execute("SELECT raw_name FROM rxnav_cache").fetchall()}
    todo = [n for n in names if n not in cached]
    log.info(f"drug_map names={len(names)} cached={len(names) - len(todo)} todo={len(todo)}")

    def work(n):
        try:
            return n, lookup(n)
        except (requests.RequestException, RetryError, KeyError, ValueError) as e:  # keep going
            log.warning(f"rxnav failed for {n!r}: {e}")
            return n, None

    done = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        batch = []
        for n, res in ex.map(work, todo):
            if res is not None:
                batch.append((n, json.dumps(res)))
            done += 1
            if len(batch) >= 200 or done == len(todo):
                con.executemany("INSERT OR REPLACE INTO rxnav_cache (raw_name, result) VALUES (?, ?)", batch)
                batch = []
                log.info(f"drug_map progress {done}/{len(todo)}")
    con.execute("""
        CREATE OR REPLACE TABLE drug_map AS
        SELECT raw_name, result->>'ingredient' AS ingredient, result->>'method' AS method,
               TRY_CAST(result->>'score' AS DOUBLE) AS score, result->>'rxcui' AS rxcui
        FROM rxnav_cache""")
    cov = con.execute("""
        SELECT SUM(CASE WHEN m.ingredient IS NOT NULL THEN 1 ELSE 0 END) / COUNT(*)::DOUBLE
        FROM silver_drug d LEFT JOIN drug_map m ON m.raw_name = d.clean_name
        WHERE d.role_cod IN ('PS','SS')""").fetchone()[0]
    log.info(f"drug_map suspect-row coverage={cov:.3f}")
    con.close()


if __name__ == "__main__":
    import sys
    run(int(sys.argv[1]) if len(sys.argv) > 1 else None)
