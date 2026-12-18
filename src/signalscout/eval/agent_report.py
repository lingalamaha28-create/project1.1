"""Summarise agent quality and cost from agent_memos (latest memo per signal).

Metrics: verifier pass rate, citation/number faithfulness (passed = 100%), evidence per memo,
LLM calls, tokens and seconds per memo. Writes reports/agent_summary.md and exports each
memo to reports/memos/.
"""
from __future__ import annotations

import json
import re

import duckdb

from signalscout.config import ROOT, db_path


def run() -> str:
    con = duckdb.connect(str(db_path()), read_only=True)
    df = con.execute("""SELECT * FROM agent_memos QUALIFY ROW_NUMBER() OVER
                        (PARTITION BY ingredient, pt ORDER BY created_at DESC) = 1
                        ORDER BY ingredient""").df()
    con.close()
    out = ROOT / "reports"
    (out / "memos").mkdir(parents=True, exist_ok=True)
    n = len(df)
    lines = ["# Agent run summary", "",
             f"- Memos: {n}",
             (f"- Passed verifier (all citations exist, all quotes verbatim, all numbers match SQL): "
             f"{(df.status == 'verified').sum()}/{n}"),
             f"- Model: {', '.join(df.model.unique())} · prompts: {', '.join(df.prompt_versions.unique())}",
             (f"- Mean per memo: {df.llm_calls.mean():.1f} LLM calls, {df.input_tokens.mean():,.0f} input / "
             f"{df.output_tokens.mean():,.0f} output tokens, {df.seconds.mean():.0f} s on CPU, cost $0 (local model)"),
             "", "| Drug | Event | Cases | Label | AI verdict | Confidence | Evidence | Verifier |",
             "|---|---|---|---|---|---|---|---|"]
    for r in df.itertuples():
        stats = json.loads(r.stats)
        lines.append(f"| {r.ingredient.title()} | {r.pt} | {stats.get('a')} | {r.label_status} | {r.verdict} | "
                     f"{r.confidence:.2f} | {len(json.loads(r.evidence))} | {r.status} |")
        slug = re.sub(r"[^a-z0-9]+", "-", f"{r.ingredient}-{r.pt}".lower()).strip("-")
        (out / "memos" / f"{slug}.md").write_text(
            f"# {r.ingredient.title()} and {r.pt}\n\n_AI-drafted signal assessment memo · {r.model} · "
            f"prompts {r.prompt_versions} · FAERS data through {r.data_through} · verifier: {r.status}. "
            f"Draft for human review, not a regulatory conclusion._\n\n{r.memo_md}\n")
    text = "\n".join(lines) + "\n"
    (out / "agent_summary.md").write_text(text)
    return text


if __name__ == "__main__":
    print(run())
