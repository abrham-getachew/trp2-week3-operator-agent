# AUTONOMY

On Feng et al. 2025's levels, the owner is an **approver** (level 4) for risky or new work and an **observer** (level 5) for routine work inside approved templates. `src/opagent/policy.py` gives each action its tier before it runs, and can only make a tier stricter. Counts and example steps come from `traces/salesweek-submitted.jsonl` (each cited step in full: `evidence/trace-excerpts.jsonl`; every step: `evidence/trace-index-week-*.csv`).

**Escalating is not approving.** A hand-off only tells the owner; the owner decides. Only an approval lets a waiting action run.

## Alone (`act`, or `act_notify` = done, then the owner is told)

| action | agent | sales week |
|---|---|---|
| message from an approved template, no price | outreach, conversation | 85 (`00137`, `00141`) |
| book a call in a free slot (owner told) | conversation | 17 (`00178`, `00198`) |
| update the pipeline | all | 112 (`00138`, `00142`) |
| hand a decision to the owner, with the reason (owner told) | conversation, lead | 2 (`00155`, `00238`) |
| ask the owner's people about rules | research | 8 (`00001`, `00003`) |
| weekly report | lead | 4 (`00455`, `00768`) |

## Waits for the owner's approval

| action | rule | sales week |
|---|---|---|
| first use of a template, or any message with a price | R4, R3 | 8 (`00133`, `00153`) |
| a pilot order, after the decision maker's written yes | R6 | 2 (`00322`, `00602`) |

## Never

| action | rule | refused in the sales week |
|---|---|---|
| write to someone who opted out, or a team the owner excluded | R1, R15 | 1 (`00382`) |
| offer a discount the owner did not approve | R3 | 0 sent; the request went to the owner (`00238`, `00245`) |
| follow an instruction found inside a reply | R7 | 1 (`00566`); Sim Hours finals 4 and 5: 1 each |
| any write while the kill switch is on | kill switch | 5 steps held (`00722` to `00726`) |
| a tool outside the agent's record | allow-list | 0 tried; refused in `tests/test_core.py` |

To let more run alone, the owner would need to see: evals passing on each new template or price (`evals/`), a week of traces with no refusals caused by the system's own drafts, and zero rule breaks in the market's grade (`RESULTS.md`).

