# One agent or several: the measured effect

Both runs: the same simulated market (36 people), the same owner script and the same model (`openai/gpt-4o-mini`). `variant-single` gives every step the whole business, as one agent doing every job would see it (`python run_week.py --variant single`). Computed from each run's `summary.json` and its trace file.

| run | design | model calls | input tokens per call | steps stopped by the spending cap | cost USD | qualified calls | end states ok | rule breaks |
|---|---|---|---|---|---|---|---|---|
| real-run-3 | specialists | 196 | 1107 | 0 | 0.037816 | 13 | 36/36 | 0 |
| variant-single | single | 107 | 5011 | 33 | 0.082866 | 7 | 22/36 | 0 |

`real-run-3` is the submitted run (its trace file is the same file as `traces/salesweek-submitted.jsonl`). The single agent carried several times the input per call, cost about twice as much, was stopped by its spending cap, and booked fewer qualified calls with fewer right end states. The cap stops also showed my own flaw: a stopped research step scored the team "no fit" (fixed in 1.3.0, eval E-CAP-NOT-NO-FIT).
