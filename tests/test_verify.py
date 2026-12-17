from signalscout.agent.verify import verify_memo

EV = [{"source_type": "pubmed", "source_id": "123", "quote": "acute pancreatitis was reported",
       "stance": "supports"}]
SRC = {"123": "In this cohort, acute   pancreatitis was reported in 4 patients."}
FACTS = [{"a": 42, "prr": 3.456, "ic025": 1.21}]


def test_clean_memo_passes():
    memo = "There were 42 cases (PRR 3.46, IC025 1.21) [FAERS:stats]. Supported [PMID:123]."
    assert verify_memo(memo, EV, SRC, FACTS) == []


def test_catches_fake_citation_quote_and_number():
    bad_ev = EV + [{"source_type": "pubmed", "source_id": "999", "quote": "made up", "stance": "supports"}]
    memo = "There were 57 cases [PMID:555]."
    issues = verify_memo(memo, bad_ev, SRC, FACTS)
    assert any("555" in i for i in issues)
    assert any("999" in i for i in issues)
    assert any("57" in i for i in issues)
