# SignalScout

**Finds hidden drug side-effect signals in FDA adverse event data and turns them into
evidence-backed, auditable safety memos, with a human reviewer making every final call.**

SignalScout is an end-to-end pharmacovigilance pipeline built on the FDA Adverse Event
Monitoring System (AEMS, formerly FAERS) quarterly files. It runs classic disproportionality
statistics to flag drug–event pairs that are reported more often than expected, then hands
the top candidates to an agent that collects evidence (drug label, PubMed, case series),
writes a signal assessment memo, and verifies every citation and number before a human
reviews it.

## Architecture

```
FDA quarterly ZIPs ──► BRONZE (raw, all text) ──► SILVER (deduped, cleaned, RxNorm-mapped)
                                                         │
                                                         ▼
                                       GOLD (case × ingredient × PT, outcomes, features)
                                                         │
                                       Signal statistics: PRR · ROR · IC (2-of-3 rule)
                                                         │
                                Bias filters: indication, lawyer reports, trend / new signal
                                                         │
                  ┌──────────────── Evidence agent ────────────────┐
                  │ label check → PubMed → case series → assessment │
                  │ → memo writer → verifier (citations + numbers)  │
                  └─────────────────────────────────────────────────┘
                                                         │
                                Human review UI ──► audit log
```

## Quick start

```bash
make setup        # Python 3.11 venv + dependencies
make pipeline     # download → bronze → silver → RxNorm map → gold → stats
make test         # full pipeline on a synthetic fixture (also runs in CI)
```

Quarters, thresholds and model settings live in `configs/settings.yaml`. Nothing is hard-coded.

## What's built (status)

| Stage | Status | Notes |
|---|---|---|
| Download + manifest | ✅ | retries, SHA-256, idempotent; `data/raw/manifest.csv` is the lineage record |
| Bronze | ✅ | all-text load, schema-drift log, row-count drop alarm, rejected lines kept in `rejects_*` |
| Silver | ✅ | case dedup (latest caseversion), FDA-deleted cases removed, age/sex/date cleaning with date precision, lawyer-report flag |
| Drug normalization | ✅ | prod_ai first, strength/form stripped, RxNav exact then approximate match, cached |
| Gold + statistics | ✅ | counts cases not rows; PRR+χ², ROR+95% CI, IC025; cumulative per-quarter trend |
| Evidence agent (LangGraph) | ✅ | label check (retrieval over label passages + LLM), PubMed search with query broadening, parallel abstract triage, SQL case series, Bradford Hill assessment, memo writer, verifier retry loop |
| Review UI + audit log | ✅ | Streamlit: signal board, signal detail (IC trend, memo with clickable PMIDs, evidence, verifier), reviewer decision → `audit_signal_decisions` |
| Evaluation + MLflow | ⏳ | |

## The AI part: an evidence agent you can audit

Each prioritized signal goes through a LangGraph state machine:

| Node | What it does | LLM? |
|---|---|---|
| `label_check` | Retrieves the most relevant passages of the FDA label (openFDA) and decides listed / unlisted / unclear, quoting the exact sentence | ✅ structured JSON |
| `literature_search` | PubMed E-utilities query, broadened automatically when there are no hits | – |
| `abstract_triage` | Labels each abstract supports / refutes / irrelevant with a verbatim quote and study type (run in parallel) | ✅ structured JSON |
| `case_series` | Age, sex, time-to-onset, % serious/fatal, dechallenge/rechallenge, co-reported drugs | – (SQL) |
| `assess` | Bradford Hill-style assessment → verdict, confidence, cited reasons | ✅ structured JSON |
| `write_memo` | Signal assessment memo modelled on EMA GVP Module IX | ✅ |
| `verify` | Every citation must exist in the retrieved evidence, every quote must appear verbatim in the source, every number must match the SQL statistics. Failures go back to `write_memo` (max 2 retries), then "needs human fix" | – (code) |

**Design rule:** numbers come from SQL, judgement and prose come from the LLM, and code checks
that the prose only uses those numbers and only cites evidence that was actually retrieved.
LLM calls are temperature 0, schema-constrained, prompt-versioned (`prompts/*.v1.md`), cached by
input hash, and logged with tokens and latency. The model is pluggable; the default is a **free
local model** (Qwen 2.5 7B via Ollama), so the whole project costs nothing to run.

### Running the agent

```bash
ollama pull qwen2.5:7b                      # https://ollama.com (Windows/macOS/Linux)
python -m signalscout.agent.run --top 5     # or --pair "SEMAGLUTIDE|Optic ischaemic neuropathy"
streamlit run src/signalscout/app/streamlit_app.py
```

## Design decisions

- **Suspect drugs only** (`role_cod` PS/SS). Concomitant drugs add noise.
- **Combination products** stay as one entity (e.g. `AMLODIPINE; VALSARTAN`).
- **Signal rule:** a ≥ 3 and at least 2 of: Evans (PRR ≥ 2, χ² ≥ 4), ROR lower CI > 1, IC025 > 0.
- **New signal:** IC025 crossed 0 in the latest cumulative quarter.
- **PT level** analysis (no MedDRA licence needed for the core results).

## Limitations

Spontaneous reports cannot prove causation and have no denominator; disproportionality
means "reported more often than expected", nothing more. Known biases include
under-reporting, stimulated reporting (litigation, media), the Weber effect and residual
duplicates. The data is de-identified by FDA; no PHI is handled. **The AI never closes a
signal on its own.**
