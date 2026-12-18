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


def test_numbers_inside_verified_quotes_are_allowed():
    src = {"777": "A prior study found ROR 94.45 for this event in 355 reports."}
    ev = [{"source_type": "pubmed", "source_id": "777", "quote": "found ROR 94.45 for this event", "stance": "supports"}]
    memo = 'Literature: "A prior study found ROR 94.45 for this event in 355 reports." [PMID:777]'
    assert verify_memo(memo, ev, src, FACTS) == []


def test_invented_quote_is_caught():
    memo = 'One paper said "semaglutide definitely causes blindness in most patients" [PMID:123].'
    issues = verify_memo(memo, EV, SRC, FACTS)
    assert any("not found verbatim" in i for i in issues)
