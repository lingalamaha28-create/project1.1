"""Run the evidence agent over prioritized signals and store every result for audit.

    python -m signalscout.agent.run --top 5
    python -m signalscout.agent.run --pair "SEMAGLUTIDE|Optic ischaemic neuropathy"
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import time

import duckdb

from signalscout.agent.graph import SignalState, build_graph, round_stats
from signalscout.agent.llm import LLM, get_llm
from signalscout.config import RUN_ID, db_path, get_logger, settings

log = get_logger(__name__)

DDL = """
CREATE TABLE IF NOT EXISTS agent_memos (
  run_id VARCHAR, memo_id VARCHAR, ingredient VARCHAR, pt VARCHAR, data_through VARCHAR,
  status VARCHAR, verdict VARCHAR, confidence DOUBLE, label_status VARCHAR,
  memo_md VARCHAR, assessment JSON, evidence JSON, case_series JSON, stats JSON,
  verifier_issues JSON, errors JSON, model VARCHAR, prompt_versions VARCHAR,
  llm_calls INT, input_tokens INT, output_tokens INT, seconds DOUBLE, created_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS audit_signal_decisions (
  decision_id VARCHAR, memo_id VARCHAR, ingredient VARCHAR, pt VARCHAR, reviewer VARCHAR,
  decision VARCHAR, comment VARCHAR, ai_verdict VARCHAR, model VARCHAR, prompt_versions VARCHAR,
  data_through VARCHAR, decided_at TIMESTAMP);
"""


def ensure_tables(con) -> None:
    for stmt in DDL.split(";"):
        if stmt.strip():
            con.execute(stmt)


def load_stats(con, ingredient: str, pt: str) -> dict:
    df = con.execute("SELECT * FROM gold_signals WHERE ingredient = ? AND pt = ?", [ingredient, pt]).df()
    if df.empty:
        raise SystemExit(f"no statistics for {ingredient} / {pt}")
    return {k: (v.item() if hasattr(v, "item") else v) for k, v in df.iloc[0].to_dict().items()
            if k not in ("ic025_trend",)}


def run_one(llm: LLM, con, ingredient: str, pt: str) -> dict:
    raw = load_stats(con, ingredient, pt)
    stats = round_stats(raw)
    app = build_graph(llm, con)
    before = (llm.usage.calls, llm.usage.input_tokens, llm.usage.output_tokens)
    t0 = time.monotonic()
    out = SignalState.model_validate(app.invoke(SignalState(drug=ingredient, pt=pt, stats=stats)))
    secs = time.monotonic() - t0
    a = out.assessment or {}
    memo_id = f"{ingredient}|{pt}|{RUN_ID}"
    row = [RUN_ID, memo_id, ingredient, pt, raw.get("through_quarter"), out.status,
           a.get("verdict"), a.get("confidence"), out.label_status, out.memo_md,
           json.dumps(a), json.dumps([e.model_dump() for e in out.evidence]),
           json.dumps(out.case_series), json.dumps(stats, default=str),
           json.dumps(out.verifier_issues), json.dumps(out.errors), llm.name,
           ",".join(dict.fromkeys(out.prompt_versions)),
           llm.usage.calls - before[0], llm.usage.input_tokens - before[1],
           llm.usage.output_tokens - before[2], round(secs, 1), dt.datetime.now()]
    con.execute(f"INSERT INTO agent_memos VALUES ({','.join('?' * len(row))})", row)
    log.info(f"memo {ingredient}/{pt}: status={out.status} verdict={a.get('verdict')} "
             f"evidence={len(out.evidence)} secs={secs:.0f}")
    return {"memo_id": memo_id, "status": out.status, "verdict": a.get("verdict")}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=None)
    ap.add_argument("--pair", action="append", default=[], help='"INGREDIENT|PT"')
    args = ap.parse_args(argv)
    con = duckdb.connect(str(db_path()))
    ensure_tables(con)
    pairs = [tuple(p.split("|", 1)) for p in args.pair]
    if not pairs:
        n = args.top or settings()["prioritize"]["top_n"]
        pairs = con.execute("SELECT ingredient, pt FROM gold_signal_priority ORDER BY rank LIMIT ?",
                            [n]).fetchall()
    llm = get_llm()
    results = [run_one(llm, con, i, p) for i, p in pairs]
    u = llm.usage
    log.info(f"agent run done memos={len(results)} verified={sum(r['status'] == 'verified' for r in results)} "
             f"llm_calls={u.calls} in_tokens={u.input_tokens} out_tokens={u.output_tokens} "
             f"cache_hits={u.cache_hits} llm_seconds={u.seconds:.0f}")
    con.close()
    return results


if __name__ == "__main__":
    main()
