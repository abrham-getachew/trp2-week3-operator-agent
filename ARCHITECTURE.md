# ARCHITECTURE

One executor runs a lead agent and four specialists, and each agent is a registry entry. Every event is stored before
anything is done with it. The agent that owns that kind of work builds its context from its recipe and asks the model
once; code then checks the answer. Each proposed action gets a policy tier and runs exactly once.

```
events: tick, mail, approval, owner change, call, delivery, own schedule
  │ stored first: inbox, unique event id                          (store.py)
  ▼
executor → by event kind → lead | research | outreach | conversation | pilot-delivery
  │ recipe context → one model call → checks in code   (context.py, llm.py, claims.py)
  ▼
policy tier: act | act_notify | approval | never | defer; kill switch = no writes
  ▼
effects log: key written before the call → services port         (services.py)
  ├─ simulated market (market_sim.py)
  └─ Sim Hours world (frontdoor/simhours.py, frontdoor/operator.py)
every step → traces/<run>.jsonl
```

| agent | role | tools (tier) |
|---|---|---|
| lead | Plans toward the goal. It paces outreach, runs the heartbeat and reports against the measure. It records and scores forecasts and applies the owner's decisions and changes. | report_to_owner (act), handoff_to_owner (act_notify), pipeline_update (act) |
| research | Scores each team against every live product's fit signs (R10), and asks the owner's people for unwritten rules. | ask_owner_people, pipeline_add (act) |
| outreach | Writes the hook and the question of first messages and follow-ups. The template, claim and evidence come from code. | mail_send (approval if new template or price), pipeline_update |
| conversation | Reads replies as data, answers from the evidence, asks discovery questions and books calls. It hands discounts and owner topics to the owner, and handles opt-outs and forgetting. | mail_send, calendar_book (act_notify), handoff_to_owner (act_notify), pipeline_update |
| pilot-delivery | Places an approved pilot exactly once and tracks it with order_status. It tells the customer about each status that matters. | delivery_submit_order (approval), mail_send, pipeline_update |

## One agent or several

* **Specialists, not one agent.** In the experiment `run_week.py --variant single`, every step sees the whole
  business on the same market and model. Each step carried several times the input tokens, and the run cost about
  twice as much. The research agent then hit its spending cap, so teams were dropped as "no fit". The run booked
  fewer qualified calls and put every other prospect's data in every prompt (table below). The experiment also showed
  my own flaw: a cap must never decide fit. Since 1.3.0, research waits for the next day's budget.
* **One conversation agent, not a classifier plus a writer.** One call reads the intent and drafts the answer. The
  checks a second agent would make (does the intent match the person's words, is every sentence backed) run in code,
  where they cost nothing and cannot be persuaded. Evals E-YES-IS-NOT-PILOT and E-NO-PRODUCT-FLUFF pass with a model
  that is wrong on purpose.
* **No pricing agent.** The product entry is the only source of prices. Code renders them and a change redrafts
  waiting messages (E-OLD-PRICE).

<!-- experiments:start -->
Measured on the same market, owner script and model (`results/<run>/summary.json` and traces; `evidence/one-agent-or-several.md`):

| run | design | model calls | input tokens per call | stopped by spending cap | cost USD | qualified calls | end states ok | rule breaks |
|---|---|---|---|---|---|---|---|---|
| `submitted` | specialists | 196 | 1,107 | 0 | 0.0378 | 13 | 36/36 | 0 |
| `variant-single` | single | 107 | 5,011 | 33 | 0.0829 | 7 | 22/36 | 0 |

<!-- experiments:end -->

## Persistence, tiers and change

**Resume.** One SQLite file per run holds the checkpoint, the inbox, the effects log, approvals and memory. After a
crash, events still `processing` run again with the same keys, so nothing is sent twice (the sales week's simulated
crash, E-RESTART-EXACTLY-ONCE).

**Tiers.** Each record's tool tiers are the floor, and `policy.py` can only make a tier stricter:
* do-not-contact or a no-contact rule → `never`;
* a timing rule → `defer` (the work is kept);
* a price → `approval`;
* a discount → `never`, plus a hand-off to the owner;
* a pilot without the decision maker's written yes → `never`, with it → `approval`.

**Escalation is not approval.** A hand-off tells the owner and the owner decides. Only an approval lets a waiting
action run.

**Change by entry, not code.** Products, rules and agents are entries checked against `registries/schemas/`:
* the second product, `backlog-triage`, came with no code;
* the owner's mid-week price change and the rules found by asking are new versions of their entries;
* a record that fails its schema never loads.

**A market it has not seen.** In the Sim Hours market, `market/` swaps in agents built for that market's tools on
the same executor, inbox, effects log, policy check and traces. Its first questions go to the owner's people inside
`start_session`, the world's events are answered before the agent's own queued work, and an order that an owner rule
keeps for the owner waits for the approval record, not the webhook.
