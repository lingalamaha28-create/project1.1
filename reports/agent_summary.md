# Agent run summary

- Memos: 3
- Passed verifier (all citations exist, all quotes verbatim, all numbers match SQL): 3/3
- Model: ollama/qwen2.5:7b · prompts: label_check.v2,abstract_triage.v2,assess.v2,write_memo.v2
- Mean per memo: 8.7 LLM calls, 4,878 input / 1,903 output tokens, 417 s on CPU, cost $0 (local model)

| Drug | Event | Cases | Label | AI verdict | Confidence | Evidence | Verifier |
|---|---|---|---|---|---|---|---|
| Bupropion | Electrocardiogram qrs complex prolonged | 96 | unlisted | needs more data | 0.65 | 4 | verified |
| Methylprednisolone | Mucormycosis | 55 | unlisted | needs more data | 0.65 | 5 | verified |
| Semaglutide | Optic ischaemic neuropathy | 773 | unlisted | needs more data | 0.60 | 4 | verified |
