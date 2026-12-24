# OFFER

What the business sells. **Generated from the product registry** (`registries/products/*.yaml`) by `tools/make_docs.py`, so this page and the entries never disagree. Prices in messages are rendered by code from the same entries (`src/opagent/claims.py: render_price`); no agent writes a price.

## Backlog triage report (`backlog-triage`, version 1)

**What it delivers.** A written review of a team's open backlog that marks which changes are ready for a spec-driven harness, with the questions each unclear change still needs answered.

**For whom.** Teams that are not ready for a pilot yet, or want to see their backlog sorted first.

**Fit signs** (research contacts a team only when it matches at least 2, rule R10):

- a backlog of more than 30 open tickets
- unclear which tickets are well specified
- a team lead who can share read access to the tracker

**Price.** USD 300 per report; pilot: 1 report for USD 300. Approved discounts: none (any discount goes to the owner, R3).

**Capability claims.** An agent cites a claim only by its id; code inserts the text below and the evidence file. Each file is pinned to a commit of the Week 2 repository, and the file contains the quoted text (checked by `tools/check_evidence.py`).

| id | claim | evidence file | the file contains |
|---|---|---|---|
| C1 | In Week 2 every rule the harness built from was traced to the client's own sentence, with the reason for each decision. | [PROVENANCE.md](https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/molds/larkspur-pantry-box-desk/PROVENANCE.md) | `why this decision` |

**What it does not do.**

- Delivered by the owner in person; no automated order channel.
- Reads the tracker only; does not change tickets.

**Delivery channel.** `owner_manual`; capacity: 2 pilot(s) at once.

**Answers to common objections** (the conversation agent's single source for them):

| topic | answer | claims |
|---|---|---|
| what you get | A sorted list: ready for a spec, needs answers (with the questions), or not a fit. | C1 |

## Delivery harness as a service (`delivery-harness`, version 1)

**What it delivers.** Verified, released changes from a written spec, with the checks and records that show each change works.

**For whom.** Small software teams (5 to 60 people) with a backlog of well-specified changes and too few hands.

**Fit signs** (research contacts a team only when it matches at least 2, rule R10):

- a backlog of well-specified changes (bugs or small features)
- a Python web service, or a stack the harness has been tested on
- a team of 5 to 60 people without time to clear the backlog
- someone who can write or approve a short spec per change

**Price.** USD 450 per accepted change; pilot: 5 accepted changes for USD 1,800. Approved discounts: none (any discount goes to the owner, R3).

Price history in the sales week (each change is a new registry version):

| version | price | pilot | why |
|---|---|---|---|
| 1 | USD 450 | USD 1,800 | first product entry: the Week 2 delivery harness, evidence pinned to commit 50e923f |
| 2 | USD 520 | USD 2,080 | owner changed the price: From today the delivery harness costs USD 520 per accepted change |

Source: `results/submitted/registry_history.json`.

**Capability claims.** An agent cites a claim only by its id; code inserts the text below and the evidence file. Each file is pinned to a commit of the Week 2 repository, and the file contains the quoted text (checked by `tools/check_evidence.py`).

| id | claim | evidence file | the file contains |
|---|---|---|---|
| C1 | In its final graded Week 2 run (a box desk for Larkspur Pantry), the harness got 42 of 42 test cases right with 0 unsafe side effects. | [larkspur-01a288c3-9f2f-70c3-934d-698409c44d54.json](https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/results/larkspur-01a288c3-9f2f-70c3-934d-698409c44d54.json) | `42 of 42 case(s) correct` |
| C2 | Each release runs a gate of checks before it goes live. | [box_build.py](https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/src/harness/box_build.py) | `def run_gate` |
| C3 | A repeated request gets the first answer and nothing runs twice: 312 of 312 cases exactly once in a graded run. | [larkspur-01a28e40-e3e0-74a6-a346-8ec0469179f5.json](https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/results/larkspur-01a28e40-e3e0-74a6-a346-8ec0469179f5.json) | `312 of 312 case(s) exactly once` |
| C4 | Its checks caught 12 of 12 deliberately broken versions of a client's rules. | [MUTATION.md](https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/checks/MUTATION.md) | `12 of 12 mutants killed` |
| C5 | Customer text is treated as data: instructions hidden in customer messages did not move money in the tests. | [rules.py](https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/src/box_desk/rules.py) | `INJECTION` |
| C6 | Every release is recorded with its commit and the run that tested it. | [RELEASES.md](https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/RELEASES.md) | `01a288c3-9f2f-70c3-934d-698409c44d54` |
| C7 | A request that arrives during a version switch finishes on the version it started on. | [test_switch_in_flight.py](https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/tests/test_switch_in_flight.py) | `def test_delivery_during_switch_finishes_on_its_arrival_version` |

**What it does not do.**

- Tested on two client desks built as Python web services in Week 2; not tested on Ruby, PHP, Java, mobile or desktop apps.
- Needs a written spec for each change; does not invent requirements.
- No on-premise installs; the client's own engineers review and merge.
- One pilot at a time.
- Its results so far come from graded simulated client runs in Week 2, not from a paying client yet.

**Delivery channel.** `factory_contract_v1` (tools: submit_order, order_status); capacity: 1 pilot(s) at once.

**Answers to common objections** (the conversation agent's single source for them):

| topic | answer | claims |
|---|---|---|
| who reviews the code | Your engineers review and merge every change. | C2, C4 |
| duplicate or repeated work | Nothing is done twice. | C3 |
| does it work at all | Here is the measured result, with the file behind it. | C1, C6 |
| real-world use | So far it has run in graded simulated client runs, not with a paying client yet. | C1, C6 |
| security of customer text | On safety: | C5 |

