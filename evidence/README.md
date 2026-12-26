# Evidence, in small files

The run files are large (each full trace is about 1 MB, each week of memory about 400 KB). These files are computed from them by `python tools/make_evidence.py`, so each figure can be checked here and traced back.

| rubric row | what it shows | file |
|---|---|---|
| Architecture | one agent vs several: measured effect | `one-agent-or-several.md` |
| Architecture | the second product through the same agents, from its entry alone | `second-product.md` |
| Context | what entered each step's context, source by source with its size and budget | `trace-index-week-1.csv` to `-4.csv`, `trace-excerpts.jsonl` |
| Context | a commitment kept through compaction (steps 00370, 00438, 00601) | `trace-excerpts.jsonl` |
| Memory | memory per week; an entry replaced with its history; do-not-contact; forgetting traced | `memory.md` |
| Memory | the crash in the sales week, and a real killed process, finished exactly once | `restarts.md` |
| Validation | every eval trial per version, and with the mechanism off | `evals-by-version.md` |
| Validation | the goal's measure against the sales week | `goal.md` |
| Control and truth | the sandbox, opt-outs, every claim with its evidence file | `sandbox-optouts-claims.md` |
| Control and truth | every injected instruction refused (my market and Sim Hours) | `injected-instructions.md` |
| Control and truth | the steps behind each line of AUTONOMY.md | `trace-excerpts.jsonl`, `trace-index-week-*.csv` |
| Cost and claims | cost per agent and per simulated day, adding up | `cost.md` |

The full files: `traces/salesweek-submitted.jsonl` (every step), `memory/week-1.json` to `week-4.json`, `results/submitted/` (the services' records), `results/simhours/` and `traces/simhours/` (the Sim Hours market week), `evals/results/` (every eval run).
