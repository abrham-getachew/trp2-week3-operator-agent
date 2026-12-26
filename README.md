# The Operator Agent (TRP2 Week 3)

An operator agent system that sells my Week 2 delivery harness (and a second product) to small software teams. It
works toward a goal and a measure its owner sets, under the owner's rules, over a four-week sales cycle. A lead
agent and four specialists (research, outreach, conversation, pilot delivery) run as entries of one agent registry,
through one executor. Every action gets a policy tier before it runs. Every capability claim comes from an evidence
file pinned in my Week 2 repository, and every step is traced.

The same agents run in two markets:
* **my simulated market** (`market/`: 30 teams, 36 people, the owner's script), with `run_week.py`;
* **the Sim Hours market world** (the Week 3 final run), behind the operator contract front door, with `operator_agent.py`.
  When the world has the market's tools, a market mode (`src/opagent/market/`) takes the place of the agents'
  handlers on the same executor, inbox, effects log, policy check and traces. System version: 1.5.5 (the Sim Hours
  graded runs ran on 1.5.4; 1.5.5 adds the fixes in FAILURES.md, last section).

What the system did in its sales week: **[RESULTS.md](RESULTS.md)**. What I claim about it, and the known gaps:
**[CLAIMS.md](CLAIMS.md)**. **The evidence in small files: [evidence/README.md](evidence/README.md)**. The run files
are large (each full trace is about 1 MB), so `tools/make_evidence.py` computes small, readable files from them:
the trace step by step per week with what entered each context, cost per agent and day, the one-agent experiment,
the second product, restarts, memory, every injected instruction, every eval trial by version.

## Run it

```
python -m venv .venv
.venv\Scripts\activate            (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env            then put your OpenRouter key in .env (never commit .env)
```

| command | what it does |
|---|---|
| `python run_week.py` | The sales week with the real model (OpenRouter). Writes `traces/`, `memory/week-*.json` and `results/submitted/`. |
| `python run_week.py --offline` | The same week with the offline rule model (no network, no cost). Output goes to `results/offline/` (`--name offline-1.5.5` for the run on 1.5.5). |
| `python run_week.py --variant single` | The experiment: every step sees the whole business, as one agent would (ARCHITECTURE.md). |
| `python evals/run_evals.py` | The evals: 24 cases, k=3 trials each, with each mechanism on ("after") and off ("before"). `--model openrouter` uses the real model. |
| `python -m pytest tests` | Unit tests, and a real process restart: the process is killed right after the mail service accepted a message, and a new process finishes the work exactly once (`tests/test_process_restart.py`). |
| `python tools/make_evidence.py` | Writes `evidence/`: small files computed from the large run files. |
| `python tools/make_docs.py` | Writes OFFER, RULES, RESULTS, AUTONOMY and the measured tables in CONTEXT, ARCHITECTURE and FAILURES from the run files. |
| `python tools/check_evidence.py` | Checks that every claim's evidence file, at its pinned commit, contains the claimed text. |
| `python tools/stress_model.py 1` | The sales week with a model that writes bad drafts on purpose. It must end with no rule break. |
| `python operator_agent.py` | The Sim Hours front door over the relay (needs `SIMHOURS_RELAY_KEY` in `.env`). |
| `python tests/run_fake_market.py` | The market mode end to end against a local fake of the Sim Hours market (`tests/fake_market.py`, start it first on port 8766): duplicates, opt-outs, an unsupported ask, an owner change, a start-week blackout, a small-company approval. |
| `python tools/make_market.py` | Writes `market/prospects/*.yaml` from the interim world's market and 27 more teams. |

## What is where

| path | what |
|---|---|
| `registries/` | Schemas and entries: the owner (`owner/abrham.yaml`), the products (`products/`), the agents (`agents/agents.yaml`) |
| `skills/` | Know-how that loads in stages: `SKILL.md` (name and description first, body when used), and the approved message templates |
| `src/opagent/core.py` | The one executor: inbox, effects log (exactly once), policy, kill switch, model calls, traces |
| `src/opagent/agents.py` | The lead and the specialists: what each does for each kind of event |
| `src/opagent/policy.py`, `claims.py`, `guards.py` | Policy tiers, evidence-backed claims, opt-out and injection guards |
| `src/opagent/memory.py`, `store.py`, `context.py` | Three-scope memory (replace, forget, compaction), the SQLite checkpoint, context recipes with budgets |
| `src/opagent/market_sim.py` | The simulated market and its services, and its own grade of the run |
| `src/opagent/market/` | Market mode for the Sim Hours market: the world's services (`world.py`), the policy check (`policy.py`), the agents (`agents.py`), text checks (`text.py`) |
| `traces/simhours/` | Every step of each Sim Hours practice and graded run, one file per run id |
| `src/opagent/frontdoor/` | The Sim Hours side: operator contract tools, relay, world client, brief-to-registry, world adapter |
| `market/` | The simulated prospects (`prospects/`) and the owner's script (`owner_script.yaml`) |
| `traces/`, `memory/`, `results/` | The submitted sales week: every step, memory at the end of each week, the services' records |
| `evals/` | Cases (`cases.yaml`, `run_evals.py`) and results per system version (`results/`) |

## Framework and models

* **Framework:** my own small Python framework, with no agent framework underneath. It uses the ideas of a
  checkpointer and a store (LangGraph persistence), but as one SQLite file, so the exactly-once rules (effects
  written before the call, keyed) live in code I can show. Libraries: `mcp` (the MCP Python SDK), `httpx`,
  `jsonschema`, `PyYAML`, `truststore`.
* **Models:** every agent uses `openai/gpt-4o-mini` through OpenRouter (the 10 Academy key), with a hard spending
  cap per day and per agent. If the model fails or a cap is reached, each agent falls back to a safe template.
  The evals and tests use an offline rule model (`src/opagent/llm.py: offline_answer`), whose traces say
  `offline-rules` and cost 0, so no figure from it can pass for a real model run.

## Credits, and what is mine

* `src/opagent/frontdoor/relay.py` and `src/opagent/frontdoor/world.py` are adapted from my Week 2 harness
  (repository trp2-week2-delivery-harness, files src/harness/relay.py and world.py there). The file headers say what changed.
* The probe (`probe.py`, `frontdoor/probe.py`) was written to learn the operator contract's calls before the
  contract PDF was shared.
* Ideas used, credited where they appear: pass^k (tau-bench 2024), context engineering and compaction (Anthropic
  2025), skills that load in stages (Agent Skills 2025), levels of autonomy (Feng et al. 2025), prompt injection
  (Greshake et al. 2023).
* Everything else is mine: the registries and schemas, the executor, the agents, the policy, memory, claims and
  guards, the simulated market and owner script, the Sim Hours adapter, the evals, the stress test and the
  document generator. Code was written with an AI pair programmer (Claude). I reviewed it and ran it, and I answer
  for every claim in it.
