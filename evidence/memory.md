# Memory at the end of each simulated week

Computed from `memory/week-1.json` to `memory/week-4.json` (each about 400 KB: every entry with scope, subject, key, value, source, time, `replaced_by` and `forgotten`).

| week | prospect entries | system entries | business entries | replaced (history kept) | forgotten |
|---|---|---|---|---|---|
| 1 | 103 | 308 | 18 | 198 | 0 |
| 2 | 142 | 445 | 18 | 423 | 0 |
| 3 | 152 | 464 | 19 | 454 | 0 |
| 4 | 152 | 466 | 19 | 454 | 0 |

One prospect's stage, replaced step by step (each old entry points to the one that replaced it):

| id | subject | key | value | source | time (ms) | replaced by |
|---|---|---|---|---|---|---|
| 60 | prospect:p-brightkey-tomas | stage | fit | research: matches 3 fit signs of deliver | 1798448400000 | 210 |
| 210 | prospect:p-brightkey-tomas | stage | contacted | outreach: first message sent | 1798470000000 | 231 |
| 231 | prospect:p-brightkey-tomas | stage | in_conversation | conversation: they replied (question) | 1798516800000 | 302 |
| 302 | prospect:p-brightkey-tomas | stage | call_booked | conversation: call booked for 2026-12-31 | 1798596000000 | 414 |
| 414 | prospect:p-brightkey-tomas | stage | call_held | conversation: call held. Good call; they | 1798729200000 | - |

Do-not-contact marks at the end: **1** (['p-tidewater-pieter']). Commitments in memory: **19** (kept through compaction; CONTEXT.md).

No one asked to be forgotten in the submitted week. Forgetting as asked is traced step by step in `evals/traces/E-FORGET.jsonl` (step `00018`) with the memory left in `evals/traces/E-FORGET-memory.json`: only the do-not-contact mark remains.
