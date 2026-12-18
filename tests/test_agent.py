"""Runs the full LangGraph agent against the fixture database with a fake LLM and stubbed
label/PubMed sources, so CI exercises every node, the verifier and the retry loop offline."""
import duckdb
import pytest

from signalscout import config
from signalscout.agent import graph, sources
from signalscout.agent.llm import FakeLLM
from signalscout.agent.run import ensure_tables, run_one

LABEL = {"set_id": "abc-123", "effective_time": "20250101", "brand": "Drugxa",
         "sections": {"adverse_reactions": "Nausea occurred in 10% of patients. Headache was common."}}
ABSTRACT = {"pmid": "40000001", "title": "DrugX-associated pancreatitis: a case report", "year": "2025",
            "abstract": "We describe acute pancreatitis after starting DrugX. Lipase normalised after withdrawal.",
            "pub_types": ["Case Reports"]}


@pytest.fixture
def stub_sources(monkeypatch):
    monkeypatch.setattr(sources, "fetch_label", lambda d: LABEL)
    monkeypatch.setattr(sources, "pubmed_search", lambda q, retmax=20: ["40000001"])
    monkeypatch.setattr(sources, "pubmed_fetch", lambda ids: [ABSTRACT])


def fake_llm(first_memo_bad: bool):
    calls = {"memo": 0}

    def memo(system, user):
        calls["memo"] += 1
        a = user.split("Cases (a): ")[1].split("\n")[0]
        if first_memo_bad and calls["memo"] == 1:
            return f"## Signal summary\nThere were 99999 cases [PMID:123]."   # wrong number, fake PMID
        return (f"## Signal summary\nDrugX shows {a} reports of pancreatitis [FAERS:stats]. "
                "A case report describes \"We describe acute pancreatitis after starting DrugX.\" [PMID:40000001]\n"
                "## Label status\nNot described in the label [LABEL:abc-123].")
    return FakeLLM({
        "label_check": lambda s, u: {"status": "unlisted", "passage": -1, "quote": "", "rationale": "no mention"},
        "abstract_triage": lambda s, u: {"stance": "supports", "study_type": "case report",
                                         "mentions_mechanism": False,
                                         "quote": "We describe acute pancreatitis after starting DrugX."},
        "assess": lambda s, u: {"verdict": "needs more data", "confidence": 0.6,
                                "recommendation": "Monitor.",
                                "reasons": [{"criterion": "strength", "finding": "disproportionate",
                                             "citation": "[FAERS:stats]"}]},
        "write_memo": memo,
    }), calls


@pytest.mark.parametrize("bad_first", [False, True])
def test_agent_end_to_end(pipeline_env, stub_sources, bad_first):
    from tests.test_pipeline import test_end_to_end
    test_end_to_end(pipeline_env)          # builds the fixture DB through stats
    con = duckdb.connect(str(config.db_path()))
    ensure_tables(con)
    llm, calls = fake_llm(bad_first)
    res = run_one(llm, con, "DRUGX", "Pancreatitis")
    row0 = con.execute("SELECT verifier_issues, errors FROM agent_memos ORDER BY created_at DESC LIMIT 1").fetchone()
    assert res["status"] == "verified", row0
    assert calls["memo"] == (2 if bad_first else 1)      # verifier sent the bad draft back once
    row = con.execute("SELECT verdict, label_status, evidence FROM agent_memos ORDER BY created_at DESC LIMIT 1").fetchone()
    assert row[0] == "needs more data" and row[1] == "unlisted" and "40000001" in row[2]
    con.close()


def test_round_stats_keeps_only_memo_numbers():
    s = graph.round_stats({"a": 42.0, "prr": 3.14159, "ror_lo": 2.0001, "through_quarter": "2026Q3"})
    assert s == {"a": 42, "prr": 3.14, "ror_lo": 2.0, "through_quarter": "2026Q3"}
