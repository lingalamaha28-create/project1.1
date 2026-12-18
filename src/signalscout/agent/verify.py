"""Anti-hallucination checks on a drafted memo. Pure code, no LLM.

1. every citation tag [PMID:x] / [LABEL:x] / [FAERS:x] refers to evidence actually collected
2. every quote attached to evidence appears verbatim in the fetched source text
3. every number in the memo matches a number in the stats / case series (within rounding)
"""
from __future__ import annotations

import re

TAG_RE = re.compile(r"\[(PMID|LABEL|FAERS):([^\]\s]+)\]")
NUM_RE = re.compile(r"(?<![\w.:-])-?\d+(?:,\d{3})*(?:\.\d+)?(?![\w:])")
_WS = re.compile(r"\s+")
QUOTE_RE = re.compile(r"[\"“]([^\"”]{8,}?)[\"”]")


def _norm(s: str) -> str:
    return _WS.sub(" ", s).strip().lower()


def allowed_numbers(*dicts) -> set[float]:
    out: set[float] = set()

    def walk(x):
        if isinstance(x, bool):
            return
        if isinstance(x, (int, float)):
            out.add(round(float(x), 2))
            out.add(round(float(x), 1))
            out.add(float(round(x)))
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)
        elif isinstance(x, str):
            for m in NUM_RE.findall(x):
                walk(float(m.replace(",", "")))
    for d in dicts:
        walk(d)
    return out


def verify_memo(memo: str, evidence: list[dict], sources: dict[str, str],
                facts: list[dict], ignore_sections: tuple[str, ...] = ("References",),
                extra_ids: set[str] | None = None) -> list[str]:
    """Return a list of issues; empty means the memo passed.

    evidence: [{source_type, source_id, quote, stance}]
    sources:  source_id -> full fetched text (abstract, label section text)
    facts:    dicts whose numbers the memo may cite (stats, case series)
    """
    issues = []
    # extra_ids: sources that were retrieved but yielded no quote (e.g. a label checked and
    # found NOT to list the event: citing it for "unlisted" is legitimate)
    known = {e["source_id"] for e in evidence} | {"stats", "case_series"} | (extra_ids or set())
    for kind, sid in TAG_RE.findall(memo):
        if sid not in known:
            issues.append(f"citation [{kind}:{sid}] is not in the collected evidence")
    for e in evidence:
        src = sources.get(e["source_id"])
        if src is None:
            issues.append(f"evidence {e['source_id']} has no fetched source text")
        elif _norm(e["quote"]) not in _norm(src):
            issues.append(f"quote for {e['source_id']} not found verbatim in source: {e['quote'][:80]!r}")
    body = memo
    for sec in ignore_sections:   # PMIDs/years in the reference list are not statistics
        body = re.split(rf"^#+\s*{sec}\b", body, flags=re.MULTILINE)[0]
    body = TAG_RE.sub("", body)
    # Quoted text: it must appear verbatim in a retrieved source. Numbers inside a verified quote
    # belong to that source (e.g. a paper's own ROR), so they are exempt from the stats check.
    all_src = " || ".join(_norm(t) for t in sources.values())
    for qt in QUOTE_RE.findall(body):
        if len(qt.split()) < 4:
            continue                       # short phrases in quotes are emphasis, not citations
        if _norm(qt.rstrip(".")) in all_src:
            body = body.replace(qt, " ")
        else:
            issues.append(f"quoted text not found verbatim in any source: {qt[:80]!r}")
    ok = allowed_numbers(*facts)
    for m in NUM_RE.findall(body):
        v = float(m.replace(",", ""))
        if v in (0, 1, 2, 3, 95, 100) or 1900 <= v <= 2100:   # ordinals, CI level, years
            continue
        if not any(abs(v - a) <= 0.051 for a in ok):
            issues.append(f"number {m} does not match any computed statistic")
    return issues
