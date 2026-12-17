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
| Evidence agent | 🚧 | label + PubMed fetchers and case series done; LLM nodes next |
| Review UI + audit log | ⏳ | |
| Evaluation + MLflow | ⏳ | |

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
