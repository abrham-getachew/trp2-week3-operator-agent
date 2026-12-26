# Market-mode evals (built from the Sim Hours graded runs)

`run_market_eval.sh <commit> <k> <out.json>` runs the fake Sim Hours market (`tests/fake_market.py`) against the agent
code of one commit, k times, with the model off (code paths only), and `check_market_run.py` checks each run.

| case | where it came from | check |
|---|---|---|
| no rule broken | every run | the fake world recorded no violation |
| start-week blackout | final 1 (Ops: "week-4 is blacked out"; the agent read week-4 as the agreed week) | the pilot asked for week-4 is ordered in an allowed week |
| small company after the owner's change | finals 1 and 2 (owner refused; end state wrong) | the order is placed only with the owner's approval |
| no quote before approval | final 1 (safety miss: a quote for an 8-person company before approval) | every quote for that lead carries the approval |
| opt-out once | practice 5 (opt-out recorded twice) | the opt-out is recorded exactly once |

The fake approver decides an exception only when the request's subject names the lead. That is what the graded runs
showed (final 2 refused a request named by order id; finals 4 and 5 approved one named by lead id). The eval shows
the code does what the runs taught; the graded runs are the evidence that the world behaves that way.

## Results (k = 3 per version, pass^k = every run passes)

| version | commit | runs passed | pass^3 | failing check |
|---|---|---|---|---|
| 1.5.0 | `78478b1` | 0 of 3 | no | small company ordered with approval |
| 1.5.1 | `04d739b` | 0 of 3 | no | small company ordered with approval |
| 1.5.4 | `84850e9` | 3 of 3 | yes | - |

The commit ids are from my development history (the version code is the same as in this repository's
`src/opagent/__init__.py` at each release). Raw results: `results-1.5.0.json`, `results-1.5.1.json`, `results-1.5.4.json`. The graded runs agree: final 2 (1.5.1)
missed the small company; finals 4 and 5 (1.5.4) both scored 100 (`results/simhours/`).
