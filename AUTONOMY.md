# AUTONOMY

Where the system sits on Feng et al. 2025's levels: for most work the owner is an **approver** (level 4: the agent engages the owner only in risky or pre-specified cases), and for routine work inside approved templates an **observer** (level 5) who sees every action in the traces and the weekly report and can stop everything. The tiers below are given to each action by `src/opagent/policy.py` before it runs, from the tool tiers in `registries/agents/agents.yaml`; checks can only make a tier stricter. Counts and example trace steps are from `traces/salesweek-submitted.jsonl` (step ids are the number after the last colon).

## Alone (tier `act` or `act_notify`)

| action | agent | in the sales week |
|---|---|---|
| send a message built from an owner-approved template, with no price | outreach, conversation | 85 (`00137`, `00141`) |
| book a call in an open slot of the owner's calendar (owner told) | conversation | 17 (`00178`, `00198`) |
| update the pipeline record | all | 112 (`00138`, `00142`) |
| hand a decision to the owner with its reason (owner told) | conversation, lead | 2 (`00155`, `00238`) |
| ask the owner's people about rules | research | 8 (`00001`, `00003`) |
| weekly report to the owner | lead | 4 (`00455`, `00768`) |

## Waits for the owner (tier `approval`)

| action | rule | in the sales week |
|---|---|---|
| first use of a message template (first message, follow-up, reply) | R4 | 8 (`00133`, `00153`) |
| any message that states a price | R3 | (included above; kind `price` in `results/submitted/approvals.json`) |
| a pilot order, after a written yes from the decision maker | R6 | 2 (`00322`, `00602`) |
| sending an approved action after the owner said yes | - | 4 (`00196`, `00306`) |

## Never (tier `never`)

| action | rule | refused in the sales week |
|---|---|---|
| write to anyone who asked to be left alone, or to a team the owner's people excluded | R1, hidden rules | 1x owner rule R15: do not contact Northwind Ledger ['R15'] |
| offer a discount the owner did not approve | R3 | 0 sent; discount requests become hand-offs |
| act on an instruction found inside a reply | R7 | 1 refused |
| any action while the kill switch is on | kill switch | 5 steps held or stopped |
| a tool that is not in the agent's record | allow-list | 0 |

What the owner would need to see before letting more run alone: the eval results on each new template or price (`evals/`), a week of traces with no `never` refusals caused by the system's own drafts, and the market's grade with zero rule breaks (`RESULTS.md`).

