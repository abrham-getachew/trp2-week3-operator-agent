# The goal's measure against the sales week

Goal: qualified calls booked. End of the week: **13 of a target of 6** (16 calls booked). Source: `results/submitted/summary.json`; each call in `results/submitted/people.json`.

| week | qualified calls | target | at risk (report as sent) | at risk (owner's rule) |
|---|---|---|---|---|
| 1 | 7 | 6 | False | False |
| 2 | 12 | 6 | False | False |
| 3 | 13 | 6 | True | False |
| 4 | 13 | 6 | True | False |

The report as sent (system 1.2.0) wrongly said "at risk" in weeks 3 and 4: the model decided it. Since 1.3.0 the decision is code; the last column is that code on this run's numbers (RESULTS.md).
