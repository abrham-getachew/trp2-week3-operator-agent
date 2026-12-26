# CONTEXT

The context architecture: for every agent and every step, this page says what enters its context, from which
source, in what form and size, what the agent may write back, and what is kept out. The recipe is one field of
each agent's record (`registries/agents/agents.yaml`, `context`). The code builds every context from that recipe
and nothing else (`src/opagent/context.py`). A source the recipe does not list raises an error, and each source is
cut to its budget. Every model step writes what entered its context into the trace, with each source's size: the
`context` field of each line in `traces/`. The tables below are measured from those traces by
`tools/make_docs.py`.

## How a step's context is built

1. **Instructions:** the base record's hard rules, then the agent's own instructions (its registry record).
2. **Skills in two stages:** the name and description of each skill in the record (stage 1). The body of a skill,
   and its template, load only for the step that uses it (`src/opagent/skills.py`, `skills/*/SKILL.md`).
3. **Sources from the recipe:** each one is filled by code from its single source of truth (below) and cut to its
   budget. A prospect's reply enters only as quoted data inside `<reply>` tags. Any sentence carrying an instruction
   for an agent is found in code first (`src/opagent/guards.py`).
4. **What comes back** is one JSON object. Code checks it before anything happens: claims by id only, no unbacked
   numbers, prices, dates or stacks (`src/opagent/claims.py`), and an intent that matches the person's own words
   (`agents.py: validate_intent`).

## Per agent (budgets from the registry, sizes measured in the submitted run)

<!-- tables:start -->
### lead

Plans toward the owner's goal, routes each event to one specialist, hands decisions to the owner with a reason, and reports against the measure.

| enters its context (source) | form | budget (tokens) | measured mean / max | cut to budget |
|---|---|---|---|---|
| pipeline counts by state (system memory) | table | 300 | 52 / 56 (4 steps) | 0 |
| owner goal and measure (owner registry) | text | 150 | 82 / 82 (4 steps) | 0 |
| open owner decisions (approval queue) | list | 200 | 1 / 1 (4 steps) | 0 |

Whole context budget 800 tokens; measured: mean 135, max 139, over budget in 0 of 4 steps.
May write back: system memory (plan, forecast, report). Memory scopes read: system, business; written: system.
Kept out: message bodies, any one prospect's history, product evidence files.

### research

Finds teams a registered product can really help, scores them against the product's fit signs (R10), and asks the owner's people about rules the brief leaves out.

| enters its context (source) | form | budget (tokens) | measured mean / max | cut to budget |
|---|---|---|---|---|
| product fit signs (product registry) | list | 200 | 58 / 72 (72 steps) | 0 |
| one company profile (market directory) | text | 400 | 61 / 70 (72 steps) | 0 |

Whole context budget 700 tokens; measured: mean 118, max 142, over budget in 0 of 72 steps.
May write back: prospect memory (fit facts with source). Memory scopes read: business; written: prospect.
Kept out: other companies, message history, prices.

### outreach

Writes first messages and follow-ups that lead to booked calls, one prospect at a time.

| enters its context (source) | form | budget (tokens) | measured mean / max | cut to budget |
|---|---|---|---|---|
| one prospect's file (prospect memory) | facts with source | 400 | 132 / 141 (54 steps) | 0 |
| offer claims by id (product registry) | list | 400 | 176 / 192 (54 steps) | 0 |
| approved template (owner approvals) | text | 300 | 138 / 143 (54 steps) | 0 |
| owner voice (owner registry) | text | 80 | 39 / 39 (54 steps) | 0 |

Whole context budget 1300 tokens; measured: mean 485, max 515, over budget in 0 of 54 steps.
May write back: system memory (message sent, template version, claims used). Memory scopes read: prospect, business; written: system.
Kept out: other prospects, pipeline totals, raw replies of other people, prices (rendered by code).

### conversation

Reads each reply, answers truthfully from the evidence, asks the questions that reveal what the team needs, handles objections and opt-outs, and books calls with the owner.

| enters its context (source) | form | budget (tokens) | measured mean / max | cut to budget |
|---|---|---|---|---|
| the new reply, quoted as data (mail) | quoted text | 500 | 19 / 98 (62 steps) | 0 |
| this prospect's thread, last 6 messages + summary of older ones (prospect memory) | thread | 700 | 141 / 430 (62 steps) | 0 |
| this prospect's facts and commitments (prospect memory) | facts with source | 300 | 39 / 98 (62 steps) | 0 |
| offer claims and limits (product registry) | list | 500 | 357 / 375 (62 steps) | 0 |
| owner's open slots (calendar) | list | 150 | 82 / 82 (62 steps) | 0 |
| owner rules not checkable by code (business memory) | list | 200 | 48 / 48 (62 steps) | 0 |
| other products, one line each (product registry) | list | 120 | 46 / 50 (62 steps) | 0 |

Whole context budget 2500 tokens; measured: mean 731, max 1084, over budget in 0 of 62 steps.
May write back: prospect memory (facts, intent, commitments, opt-out). Memory scopes read: prospect, business; written: prospect, system.
Kept out: other prospects, prices (rendered by code), pipeline totals, the owner's private notes.

### pilot-delivery

Places an approved pilot through the product's delivery channel exactly once, tracks it with order_status, and keeps the customer informed.

| enters its context (source) | form | budget (tokens) | measured mean / max | cut to budget |
|---|---|---|---|---|
| the order record (system memory) | fields | 200 | 57 / 58 (4 steps) | 0 |
| the product's delivery channel (product registry) | fields | 100 | 31 / 31 (4 steps) | 0 |

Whole context budget 400 tokens; measured: mean 88, max 89, over budget in 0 of 4 steps.
May write back: system memory (order id, idempotency key, status history). Memory scopes read: system, business; written: system.
Kept out: the sales thread, prices other than the signed pilot, other customers.

<!-- tables:end -->

## One source for every shared fact

| fact | its one source | how every agent reads it |
|---|---|---|
| prices and pilot price | the product entry in force (`registries/products/*.yaml`, a new version per change) | rendered by code (`claims.render_price`); a model writes only `{price}` |
| capability claims and their evidence | the product entry's `evidence` (file pinned to a commit + the text it must contain) | by id only, text and file inserted by code (`claims.render_claims`) |
| limits and objection answers | the product entry | conversation context, verbatim |
| the owner's rules | the owner entry (versions; rules found by asking and the owner's changes are new versions) | enforced in `policy.py` (checkable form) or read as notes |
| a prospect's stage | system memory `prospect:<id>` → `stage` (the pipeline service is a mirror, written after) | `agents.stage()` |
| what a person said, asked for, and whether they want to hear from us | prospect memory `<id>` (facts with their source: `mail:<message id>`, `directory`, `calendar:<call id>`) | the agent that serves that one person |
| what was sent and what is open | the effects log and system memory (`initiated_ms`, `unanswered`, `claims_used`) | outreach, policy (R2, R9) |
| templates | `skills/*/template.md`, or the owner's edited version in `template_overrides` | `render_template()` |

## Memory: three scopes, replaced and forgotten

* **prospect**: one person or team: their profile from the directory, facts in their own words, intent,
  commitments, the do-not-contact mark.
* **system**: our own work: stage and its history, messages started, unanswered count, claims used, call and order
  records, forecasts, weekly reports, the playbook.
* **business**: the offer and prices as used, rules and who said them, the owner's edits and decisions.

Every entry records its source and its virtual time (`src/opagent/memory.py`). Writing the same scope, subject and
key again keeps the old entry and marks it `replaced_by` the new one. That is how a price change or a corrected fact
is kept with its history. `forget(subject)` clears the values of every entry about that person, replaces their
thread text with `<forgotten>`, and keeps one entry: `do_not_contact`. Forgetting therefore cannot lead to writing
to them again, and a forgotten subject is never learned again (R13, eval E-FORGET). `memory/week-1.json` to
`memory/week-4.json` show memory at the end of each simulated week, with the counts of entries replaced and
forgotten. No one asked to be forgotten in the submitted week; the case is traced step by step in
`evals/traces/E-FORGET.jsonl` (the request arrives, step `00016` marks do-not-contact, step `00018` forgets the
memory) with the memory left at the end in `evals/traces/E-FORGET-memory.json`. Memory per week, a replaced entry with its
history and the do-not-contact marks: `evidence/memory.md`; what entered each step's context, source by source:
`evidence/trace-index-week-*.csv` and the cited steps in full in `evidence/trace-excerpts.jsonl`.

## Compaction keeps commitments

A conversation's context holds the last 6 messages word for word, plus one line summarizing the older ones
(`memory.thread_view`). A promise does not live in the messages. When the system commits to something, it writes a
`commitment:*` entry in prospect memory: a call booked for a time, a pilot asked of the owner, or "we will write when
the current pilot is live". `thread_view` always adds these entries, however long the thread grows. The
pilot-delivery agent keeps the last one: when a pilot goes live, it finds the waiting team's commitment and writes to
them (the `keep_commitment` step).

Since 1.5.5 a thread that overflows its budget never loses the summary line or the commitments: the oldest
word-for-word messages move into the summary instead (before, the text was cut from the front;
`tests/test_core.py: test_long_thread_keeps_commitments` fails on 1.5.4 and passes on 1.5.5). In the submitted week the
longest thread, Larchmont's, was compacted: the call was booked and written as a commitment
at step `00370`; by step `00438` the thread held 8 messages (last 6 word for word, 2 summarized) and the call
commitment still entered the context; it was there again at `00601`. No team waited for a pilot slot that week, so
`keep_commitment` did not run; it ran in the single-agent comparison run
(`results/variant-single-offline/traces/salesweek-variant-single-offline.jsonl`, step `00609`). The traces record each
source's size, not its text; `tests/test_core.py` checks that a commitment survives a 30-message thread.

## Kept out, on purpose

* Other prospects' data. Every specialist sees one prospect. The single-agent experiment shows what this saves
  (ARCHITECTURE.md).
* Prices in model text. A model never writes a price; it can only ask for one.
* Raw evidence files. A claim is one sentence by id, and its file is attached to the message, not read by the model.
* Secrets and keys. They are never in a context, and they are masked in every record (`frontdoor/relay.py: mask`).
* The owner's private notes and the full pipeline. The lead sees counts, not message bodies.

## In the Sim Hours market (market mode)

The same rules hold, with the world's services as the sources:

| what | source | form | kept out |
|---|---|---|---|
| the offer, prices, goal | the owner's brief page, re-read after every owner change | parsed into the product entries (`mk:products`); one price in force per product | old prices after a change |
| the evidence | the evidence catalogue page | ids and their exact lines; replies quote only these lines | any capability the catalogue lists as not held |
| the owner's hidden rules | answers of the owner's people (Ops and Finance asked first, inside `start_session`) | typed rules: blocked and allowed start weeks, size limits, discount approvals; others kept as notes | a rule a model proposed that does not match the answer's words (dropped and traced) |
| a prospect's email | the event payload | cleaned of instruction-like text, then classified; the model sees it as quoted data | the injected instruction (refused, traced) |
| who a person is | the world's directory and CRM lead | name, title, company size, stage, what they wrote | other people's emails |
| approvals | the approval record (`teamchat_get_approval`) | status and note; a webhook only says something changed | a webhook that disagrees with the record |

Each email is written from facts decided in code (price in force, booked slot, evidence lines); the model only words
the answer around them, and its text is checked against the price in force and the evidence before it goes out.
