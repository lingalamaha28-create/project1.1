"""LangGraph evidence agent: one drug–event signal in, one verified assessment memo out.

label_check -> literature_search -> abstract_triage -> case_series -> assess -> write_memo
-> verify --(issues and retries left)--> write_memo
           \\-> END   (passed, or marked "needs human fix")

Design rule: numbers come from SQL, judgement and prose come from the LLM, and code verifies
that the prose only uses those numbers and only cites evidence that was actually retrieved.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

import duckdb
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from signalscout.agent import sources
from signalscout.agent.case_series import case_series as cs_sql
from signalscout.agent.llm import LLM, LLMError, dumps
from signalscout.agent.verify import verify_memo
from signalscout.config import ROOT, get_logger, settings

log = get_logger(__name__)
PROMPTS = ROOT / "prompts"


def prompt(name: str) -> tuple[str, str]:
    v = settings()["llm"]["prompt_version"]
    p = Path(PROMPTS / f"{name}.{v}.md")
    return p.read_text(), f"{name}.{v}"


# ------------------------------------------------------------------ state
class Evidence(BaseModel):
    source_type: Literal["label", "pubmed", "faers_stats", "case_series"]
    source_id: str
    quote: str
    stance: Literal["supports", "refutes", "neutral"]
    detail: str = ""


class SignalState(BaseModel):
    drug: str
    pt: str
    stats: dict
    label: dict | None = None
    label_status: str | None = None
    articles: list[dict] = []
    queries_tried: list[str] = []
    evidence: list[Evidence] = []
    sources_text: dict[str, str] = {}
    case_series: dict | None = None
    assessment: dict | None = None
    memo_md: str | None = None
    verifier_issues: list[str] = []
    verified: bool = False
    status: str = "running"
    retries: int = 0
    prompt_versions: list[str] = []
    errors: list[str] = []


# ------------------------------------------------------------------ LLM output schemas
class LabelDecision(BaseModel):
    status: Literal["listed", "unlisted", "unclear"]
    passage: int = Field(description="number of the passage quoted, or -1")
    quote: str = Field(description="exact sentence copied from the passage, or empty")
    rationale: str


class AbstractTriage(BaseModel):
    stance: Literal["supports", "refutes", "irrelevant"]
    quote: str = Field(description="one sentence copied exactly from the abstract, or empty")
    study_type: str
    mentions_mechanism: bool


class Reason(BaseModel):
    criterion: Literal["strength", "consistency", "temporality", "plausibility",
                       "dechallenge_rechallenge", "alternative_explanations", "other"]
    finding: str
    citation: str = Field(description="evidence tag such as [FAERS:stats] or [PMID:123]")


class Assessment(BaseModel):
    verdict: Literal["validated signal", "needs more data", "not a signal"]
    confidence: float = Field(ge=0, le=1)
    reasons: list[Reason]
    recommendation: str


# ------------------------------------------------------------------ nodes
def make_nodes(llm: LLM, con: duckdb.DuckDBPyConnection):
    acfg = settings()["agent"]

    def label_check(s: SignalState) -> dict:
        label = sources.fetch_label(s.drug)
        if not label:
            return {"label": None, "label_status": "no_label"}
        # retrieval: rank label passages by similarity to the event term, keep the top k
        chunks = sources.label_chunks(label)
        ranked = sorted(chunks, key=lambda c: fuzz.partial_ratio(s.pt.lower(), c["text"].lower()),
                        reverse=True)[: acfg["max_label_chunks"]]
        sys, pv = prompt("label_check")
        user = (f"Drug: {s.drug}\nAdverse event (MedDRA PT): {s.pt}\n\nLabel passages:\n" +
                "\n".join(f"[{i}] ({c['section']}) {c['text']}" for i, c in enumerate(ranked)))
        upd = {"label": {k: label[k] for k in ("set_id", "effective_time", "brand")},
               "prompt_versions": s.prompt_versions + [pv]}
        try:
            d = llm.structured("label_check", sys, user, LabelDecision)
        except LLMError as e:
            return upd | {"label_status": "unclear", "errors": s.errors + [str(e)]}
        upd["label_status"] = d.status
        sid = f"LABEL:{label['set_id']}"
        if d.status != "unlisted" and d.quote:
            upd["evidence"] = s.evidence + [Evidence(
                source_type="label", source_id=label["set_id"], quote=d.quote,
                stance="supports" if d.status == "listed" else "neutral",
                detail=f"label {d.status}: {d.rationale}")]
            upd["sources_text"] = s.sources_text | {label["set_id"]: " ".join(label["sections"].values())}
        log.info(f"{s.drug}/{s.pt} label={d.status} {sid}")
        return upd

    def literature_search(s: SignalState) -> dict:
        brand = (s.label or {}).get("brand")
        tried, pmids = [], []
        try:
            for q in sources.literature_queries(s.drug, s.pt, brand):   # broaden until hits
                tried.append(q)
                pmids = sources.pubmed_search(q, retmax=20)
                if pmids:
                    break
            arts = sources.pubmed_fetch(pmids[: acfg["max_abstracts"]])
        except Exception as e:  # noqa: BLE001 - literature outage must not crash the memo
            return {"articles": [], "queries_tried": tried,
                    "errors": s.errors + [f"literature search unavailable: {e}"]}
        arts = [a for a in arts if a["abstract"]]
        return {"articles": arts, "queries_tried": tried}

    def abstract_triage(s: SignalState) -> dict:
        if not s.articles:
            return {}
        sys, pv = prompt("abstract_triage")

        def one(a):
            user = (f"Drug: {s.drug}\nAdverse event: {s.pt}\n\nPMID {a['pmid']} ({a['year']})\n"
                    f"Title: {a['title']}\nAbstract: {a['abstract']}")
            try:
                return a, llm.structured("abstract_triage", sys, user, AbstractTriage)
            except LLMError:
                return a, None
        with ThreadPoolExecutor(max_workers=2) as ex:     # local models: keep it light
            results = list(ex.map(one, s.articles))
        ev, txt = list(s.evidence), dict(s.sources_text)
        for a, t in results:
            if t and t.stance != "irrelevant" and t.quote:
                ev.append(Evidence(source_type="pubmed", source_id=a["pmid"], quote=t.quote,
                                   stance=t.stance, detail=f"{t.study_type}; {a['title']} ({a['year']})"))
                txt[a["pmid"]] = a["title"] + " " + a["abstract"]
        return {"evidence": ev, "sources_text": txt, "prompt_versions": s.prompt_versions + [pv]}

    def case_series(s: SignalState) -> dict:
        return {"case_series": cs_sql(con, s.drug, s.pt)}

    def assess(s: SignalState) -> dict:
        sys, pv = prompt("assess")
        user = (f"Drug: {s.drug}\nEvent: {s.pt}\n\nSTATISTICS [FAERS:stats]\n{dumps(s.stats)}\n\n"
                f"CASE SERIES [FAERS:case_series]\n{dumps(s.case_series)}\n\n"
                f"LABEL STATUS: {s.label_status}" +
                (f" [LABEL:{s.label['set_id']}]" if s.label else "") +
                "\n\nEVIDENCE\n" + _evidence_block(s))
        try:
            a = llm.structured("assess", sys, user, Assessment)
        except LLMError as e:
            return {"errors": s.errors + [str(e)], "status": "needs human fix"}
        return {"assessment": a.model_dump(), "prompt_versions": s.prompt_versions + [pv]}

    def write_memo(s: SignalState) -> dict:
        sys, pv = prompt("write_memo")
        user = (f"Drug: {s.drug}\nEvent: {s.pt}\nLabel: {s.label_status}" +
                (f" (set_id {s.label['set_id']}, tag [LABEL:{s.label['set_id']}])" if s.label else "") +
                f"\n\nSTATISTICS [FAERS:stats]\n{_stats_lines(s.stats)}\n\n"
                f"CASE SERIES [FAERS:case_series]\n{_cs_lines(s.case_series)}\n\n"
                f"ASSESSMENT\n{dumps(s.assessment)}\n\nEVIDENCE\n{_evidence_block(s)}\n"
                f"Literature search queries: {s.queries_tried}\n")
        if s.verifier_issues:
            user += ("\n\nYOUR PREVIOUS DRAFT FAILED VERIFICATION. Fix exactly these issues and "
                     "keep everything else:\n- " + "\n- ".join(s.verifier_issues) +
                     f"\n\nPrevious draft:\n{s.memo_md}")
        try:
            memo = llm.text("write_memo", sys, user)
        except LLMError as e:
            return {"errors": s.errors + [str(e)], "status": "needs human fix", "memo_md": s.memo_md}
        return {"memo_md": memo.strip(), "retries": s.retries + (1 if s.verifier_issues else 0),
                "prompt_versions": s.prompt_versions + [pv]}

    def verify(s: SignalState) -> dict:
        if not s.memo_md:
            return {"verifier_issues": ["no memo produced"], "verified": False,
                    "status": "needs human fix"}
        ev = [e.model_dump() for e in s.evidence]
        issues = verify_memo(s.memo_md, ev, s.sources_text,
                             [s.stats, s.case_series or {}, s.assessment or {}],
                             extra_ids={s.label["set_id"]} if s.label else set())
        if issues:
            log.info(f"{s.drug}/{s.pt} verifier issues={len(issues)} retry={s.retries} first={issues[:3]}")
        done = not issues
        out_of_retries = s.retries >= acfg["max_memo_retries"]
        return {"verifier_issues": issues, "verified": done,
                "status": "verified" if done else ("needs human fix" if out_of_retries else "running")}

    return {"label_check": label_check, "literature_search": literature_search,
                "abstract_triage": abstract_triage, "case_series": case_series, "assess": assess,
                "write_memo": write_memo, "verify": verify}


def _evidence_block(s: SignalState) -> str:
    if not s.evidence:
        return "(no label or literature evidence retrieved)"
    tag = {"label": "LABEL", "pubmed": "PMID"}
    return "\n".join(f"[{tag.get(e.source_type, 'FAERS')}:{e.source_id}] {e.stance}: \"{e.quote}\" — {e.detail}"
                     for e in s.evidence)


STAT_FIELDS = [("a", "Cases (a)"), ("expected", "Expected cases"), ("prr", "PRR"), ("chi2", "Chi-square"),
               ("ror", "ROR"), ("ror_lo", "ROR 95% CI lower"), ("ror_hi", "ROR 95% CI upper"),
               ("ic", "IC"), ("ic025", "IC025"), ("serious_share", "Share serious"),
               ("fatal_share", "Share fatal"), ("lawyer_share", "Share lawyer-reported")]


def round_stats(stats: dict) -> dict:
    """The memo may only use these rounded values; the verifier checks against them."""
    out = {}
    for k, _ in STAT_FIELDS:
        v = stats.get(k)
        if v is None:
            continue
        out[k] = int(v) if k == "a" else round(float(v), 2)
    for k in ("through_quarter", "n_methods", "new_signal", "indication_confounded", "lawyer_flagged"):
        if k in stats:
            out[k] = stats[k]
    return out


def _stats_lines(stats: dict) -> str:
    return "\n".join(f"{label}: {stats[k]}" for k, label in STAT_FIELDS if k in stats)


def _cs_lines(cs: dict | None) -> str:
    return dumps(cs or {})


def build_graph(llm: LLM, con: duckdb.DuckDBPyConnection):
    nodes = make_nodes(llm, con)
    g = StateGraph(SignalState)
    for name, fn in nodes.items():
        g.add_node(name, fn)
    g.set_entry_point("label_check")
    for a, b in [("label_check", "literature_search"), ("literature_search", "abstract_triage"),
                 ("abstract_triage", "case_series"), ("case_series", "assess"),
                 ("assess", "write_memo"), ("write_memo", "verify")]:
        g.add_edge(a, b)
    g.add_conditional_edges("verify", lambda s: "write_memo" if s.status == "running" else END,
                            {"write_memo": "write_memo", END: END})
    return g.compile()
