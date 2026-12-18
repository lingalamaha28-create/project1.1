"""Rank flagged signals so only the top N go to the (expensive) evidence agent.

priority = 0.30 serious_share + 0.20 IME + 0.20 novelty + 0.15 trend + 0.15 strength - penalties
Novelty is a cheap fuzzy match of the PT against the cached openFDA label; ambiguous
cases are left for the agent's LLM label check.
"""
from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from rapidfuzz import fuzz

from signalscout.agent.sources import fetch_label
from signalscout.config import ROOT, db_path, get_logger, settings

log = get_logger(__name__)
IME_PATH = ROOT / "configs" / "ime_terms.txt"   # EMA Important Medical Events PTs, one per line


def load_ime() -> set[str]:
    p = Path(IME_PATH)
    return {line.strip().lower() for line in p.read_text().splitlines() if line.strip()} if p.exists() else set()


def label_match(pt: str, label: dict | None) -> tuple[str, float]:
    """'listed' (score >= 90), 'unclear' (70-90), 'unlisted' (< 70), or 'no_label'."""
    if not label:
        return "no_label", 0.0
    text = " ".join(label["sections"].values()).lower()
    score = fuzz.partial_ratio(pt.lower(), text)
    return ("listed" if score >= 90 else "unclear" if score >= 70 else "unlisted"), float(score)


def run() -> pd.DataFrame:
    cfg = settings()["prioritize"]
    top_n = cfg["top_n"]
    con = duckdb.connect(str(db_path()))
    sig = con.execute("""SELECT * FROM gold_signals
                         WHERE is_signal AND a >= ? AND NOT regexp_matches(pt, ?)
                         ORDER BY ic025 DESC LIMIT ?""",
                      [cfg["min_cases"], cfg["non_clinical_pt_regex"], cfg["candidate_pool"]]).df()
    ime = load_ime()
    sig["ime_flag"] = sig.pt.str.lower().isin(ime).astype(float)
    labels = {d: fetch_label(d) for d in sig.ingredient.unique()}
    lm = sig.apply(lambda r: label_match(r.pt, labels.get(r.ingredient)), axis=1)
    sig["label_prescreen"] = [x[0] for x in lm]
    sig["label_score"] = [x[1] for x in lm]
    sig["novelty"] = sig.label_prescreen.map({"unlisted": 1.0, "unclear": 0.5, "no_label": 0.5,
                                              "listed": 0.0})
    slope = sig.ic025_slope.fillna(0)
    sig["trend"] = (slope.clip(lower=0) / max(slope.clip(lower=0).max(), 1e-9))
    sig["strength"] = (sig.ic025 / sig.ic025.max()).clip(0, 1)
    sig["poisoning_context"] = sig.pt.str.contains(cfg["poisoning_pt_regex"], regex=True)
    pen = (0.25 * sig.indication_confounded.astype(float) + 0.25 * sig.lawyer_flagged.astype(float)
           + cfg["poisoning_penalty"] * sig.poisoning_context.astype(float))
    sig["priority"] = (0.30 * sig.serious_share.fillna(0) + 0.20 * sig.ime_flag
                       + 0.20 * sig.novelty + 0.15 * sig.trend + 0.15 * sig.strength - pen)
    sig = sig.sort_values("priority", ascending=False).reset_index(drop=True)
    sig["rank"] = np.arange(1, len(sig) + 1)
    def _trend_json(t):
        vals = [] if t is None else list(t)
        return json.dumps([None if v is None or pd.isna(v) else round(float(v), 3) for v in vals])
    keep = sig.drop(columns=["ic025_trend"]).assign(ic025_trend=sig.ic025_trend.map(_trend_json))
    con.register("p_df", keep)
    con.execute("CREATE OR REPLACE TABLE gold_signal_priority AS SELECT * FROM p_df")
    log.info(f"prioritized {len(sig)} signals; top {top_n} go to the agent; IME terms={len(ime)}")
    con.close()
    return sig.head(top_n)


if __name__ == "__main__":
    run()
