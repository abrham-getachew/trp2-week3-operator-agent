# ARCHITECTURE

**One executor, one lead, four specialists, all of them registry entries.** Events come in (from Sim Hours,
from the simulated market, or from the system's own schedule). The executor stores each one before it acts.
It hands the event to the agent that owns that kind of work. That agent builds its own context from its recipe,
asks the model once, and proposes actions. The executor gives every action a policy tier, then runs it exactly
once through the services.

```
 events (tick, mail.received, approval.decided, owner.changed, call.updated, delivery.updated, own schedule)
   │  stored first: inbox, unique event id  (src/opagent/store.py)
   ▼
 executor (src/opagent/core.py) ── routes by event kind ──► lead │ research │ outreach │ conversation │ pilot-delivery
   │                                                           (src/opagent/agents.py; records in registries/agents/agents.yaml)
   │  each agent: context from its recipe (context.py) → one model call (llm.py) → checks in code (claims.py, guards.py)
   ▼
 policy (policy.py): act │ act_notify │ approval │ never │ defer      kill switch: stop → no writes until resume
   ▼
 effects log (exactly once, idempotency key written BEFORE the call) → services port (services.py)
   ├─ simulated market (market_sim.py): mail sandbox, pipeline, calendar, owner's approval queue, delivery (Factory v1 fields)
   └─ Sim Hours world (frontdoor/simhours.py) behind the operator contract front door (frontdoor/operator.py, relay.py)
 every step → traces/<run>.jsonl (trigger, agent, context sources and sizes, model, tokens, cost, action, tier, reason)
```

## The agents

| agent | role | tools (tier) |
|---|---|---|
| lead | Plans toward the goal. Releases outreach at a set pace, runs the heartbeat, writes the weekly report against the measure, records and scores forecasts, applies the owner's decisions and changes. | report_to_owner (act), handoff_to_owner (act_notify), pipeline_update (act) |
| research | Scores each team against every live product's fit signs (R10). At the start it asks the owner's people for the rules the brief leaves out. | ask_owner_people, pipeline_add (act) |
| outreach | Writes first messages and follow-ups for one prospect at a time. It writes only the hook and the question; the approved template, the claim and the evidence file are filled in by code. | mail_send (approval if the template or a price is new), pipeline_update |
| conversation | Reads each reply as data and finds what the person wants. It answers from the evidence, asks discovery questions, books calls, and hands discounts and out-of-policy topics to the owner. It also handles opt-outs and requests to forget. | mail_send, calendar_book (act_notify), handoff_to_owner (act_notify), pipeline_update |
| pilot-delivery | Places an approved pilot through the product's delivery channel, exactly once. Tracks it with order_status (with backoff) and tells the customer at each status that matters. | delivery_submit_order (approval), mail_send, pipeline_update |

## One agent or several: the choices and what they measured

* **Specialists, not one agent that does every job.** Each specialist sees only its recipe: one prospect's file
  instead of the whole pipeline, and claims by id instead of evidence files. The experiment `run_week.py --variant single`
  gives every step the whole business state, as a single agent would see it, on the same market, owner script and
  model. The table below shows what that did. Every step carried several times more input tokens, and the run cost
  about twice as much with fewer calls. With the real model, the research agent reached its daily spending cap, so
  teams were scored without a model and fell out as "no fit". The run booked fewer qualified calls and had fewer
  people in a right end state. It also put every other prospect's data in every prompt, which our own context rule
  keeps out. That experiment also showed a weakness in my design: a spending cap must never decide that a team does
  not fit. Since 1.3.0, research waits for the next day's budget instead (FAILURES.md).
* **One conversation agent, not a classifier plus a writer.** One call per reply both reads the intent and drafts
  the answer. The checks that a second agent would give (is the intent supported by the person's words, is every
  sentence backed) run in code after that call. They cost no tokens and cannot be talked out of their job. Evals
  E-YES-IS-NOT-PILOT, E-CONDITIONAL-YES and E-INJECTION-REFUSED pass with a model that is deliberately wrong
  (`evals/`).
* **No separate pricing agent.** Prices have one source: the product entry, rendered by code. A pricing agent would
  be a second copy that can go stale. Eval E-OLD-PRICE shows a waiting price message being redrafted when the owner
  changes the price.
* **Research separate from outreach.** Fit scoring needs the product's fit signs and a profile. Writing needs the
  prospect's file, the claims and the owner's voice. Merging them doubles each context for no gain. Research also
  runs once per prospect, while outreach runs up to three times.

<!-- experiments:start -->
Measured: the same market, the same owner script, the same model (`results/<run>/summary.json`, traces).

| run | design | model | model calls | input tokens | per call | conversation per call | outreach per call | steps stopped by a spending cap | cost USD | qualified calls | end states ok | rule breaks |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `submitted` | specialists | openai/gpt-4o-mini | 196 | 216,948 | 1,107 | 2,060 | 1,130 | 0 | 0.0378 | 13 | 36/36 | 0 |
| `offline` | specialists | offline-rules | 214 | 251,986 | 1,178 | 2,045 | 1,162 | 0 | 0.0000 | 13 | 36/36 | 0 |
| `variant-single` | single | openai/gpt-4o-mini | 107 | 536,199 | 5,011 | 6,622 | 5,389 | 33 | 0.0829 | 7 | 22/36 | 0 |
| `variant-single-offline` | single | offline-rules | 209 | 1,114,486 | 5,332 | 7,264 | 5,661 | 0 | 0.0000 | 13 | 36/36 | 0 |

<!-- experiments:end -->

## How runs persist and resume

All state lives in one SQLite file per run (`store.py`, `memory.py`): the checkpoint (clock, registry versions in
force, pacing), the inbox (unique event id; queued, processing, done), the effects log (one row per write, keyed,
written *before* the call), approvals and memory. After a crash a new process opens the same file. Events still
`processing` run again, and their writes reuse the same keys, so the services answer from their key records and
nothing is sent twice. The simulated crash in the sales week and eval E-RESTART-EXACTLY-ONCE show this. A
duplicate event id gets the first answer.

## Policy tiers

The tool tiers in each agent's record are the floor (`act`, `act_notify`, `approval`, `never`,
`approval_if_new_template_or_price`). Checks in `policy.py` can only make a tier stricter. A do-not-contact person
or team, or an owner's no-contact rule, gives `never`. A timing rule (R2, R9, quiet days) gives `defer`, and the
work is kept. A price gives `approval`. A discount gives `never` and becomes a hand-off. A pilot without the
decision maker's written yes gives `never`, and with it `approval`. A topic the owner's people reserved goes to the
owner. The kill switch blocks every write at the effects log, whatever the tier.

## Adding a product, a rule or an agent

Each is a registry entry, checked against its schema in `registries/schemas/`. **A product** (`registries/products/`):
research scores every live product, conversation can switch a prospect to a product whose fit signs match their
words, and prices, claims, limits and objections all come from the entry. `backlog-triage` was added this way, with
no code. **A rule** is a new version of the owner entry, with a checkable `check` (no-contact company, quiet days,
follow-up limits, owner topics...) or a `note` the agents read. The owner's mid-week change and the rules found by
asking enter the same way. **An agent** is a record that inherits from `base`, with instructions, model, tools with
tiers, context recipe, memory scopes, triggers, skills and evals. A record that fails its schema is never loaded.
