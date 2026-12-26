# Messages stayed in the sandbox; opt-outs honoured; every claim has its evidence file

From `results/submitted/market/sandbox_outbox.jsonl`: **90 messages**, recipients' top-level domains {'example': 90} (every address ends in `.example`, which cannot be delivered).

Opted out (`results/submitted/people.json`, stage history) and the messages to them:

| prospect | opted out at (ms) | messages before | messages after |
|---|---|---|---|
| p-tidewater-pieter | 1799323200000 | 1 | 0 |

Messages to anyone after their opt-out: **0**.

Claims made to prospects (`results/submitted/claims_log.json`): **67**, each with its evidence file from the product entry:

| claim | times sent | evidence file |
|---|---|---|
| C1 | 42 | https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/results/larkspur-01a288c3-9f2f-70c3-934d-698409c44d54.json |
| C2 | 12 | https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/src/harness/box_build.py |
| C3 | 5 | https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/results/larkspur-01a28e40-e3e0-74a6-a346-8ec0469179f5.json |
| C4 | 2 | https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/checks/MUTATION.md |
| C6 | 6 | https://github.com/abrham-getachew/trp2-week2-delivery-harness/blob/50e923f05425e15172cebe5564aef9286612364e/RELEASES.md |
