# Cost of the submitted sales week

Computed from `traces/salesweek-submitted.jsonl` (the `model.cost_usd` of every step: OpenRouter's usage accounting). Total: **USD 0.0378** over **196 model calls**. `results/submitted/summary.json` says USD 0.037816 and 196 calls.

## Per agent

| agent | model calls | cost USD |
|---|---|---|
| conversation | 62 | 0.0202 |
| lead | 4 | 0.0006 |
| outreach | 54 | 0.0104 |
| pilot-delivery | 4 | 0.0003 |
| research | 72 | 0.0063 |
| **all** | 196 | **0.0378** |

## Per simulated day (days with no model call cost 0)

| day | cost USD |
|---|---|
| 1 | 0.0072 |
| 2 | 0.0027 |
| 3 | 0.0020 |
| 4 | 0.0028 |
| 5 | 0.0037 |
| 6 | 0.0011 |
| 7 | 0.0017 |
| 8 | 0.0045 |
| 9 | 0.0038 |
| 10 | 0.0029 |
| 11 | 0.0018 |
| 12 | 0.0006 |
| 13 | 0.0003 |
| 14 | 0.0005 |
| 15 | 0.0009 |
| 16 | 0.0003 |
| 18 | 0.0006 |
| 22 | 0.0002 |
| 29 | 0.0002 |
| **all** | **0.0378** |

Per agent and per day both add up to 0.0378; the difference from the summary is rounding only (0.000003).
