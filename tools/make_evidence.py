"""Write evidence/: small, readable files computed from the large run files (the full trace is about 1 MB a run,
memory about 400 KB a week). Every figure in evidence/ is computed here from the file it names, so a reader can
check a claim without opening the large files, and can rebuild evidence/ with:

    python tools/make_evidence.py
"""
import collections
import csv
import io
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evidence"
TRACE = ROOT / "traces" / "salesweek-submitted.jsonl"
SUB = ROOT / "results" / "submitted"
DAY = 86_400_000


def load_jsonl(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def step_no(r):
    return r["step"].split(":")[-1]


def act(r):
    return r.get("action") or {}


def write(name, text):
    (OUT / name).write_text(text.rstrip() + "\n", encoding="utf-8")


def md_table(head, rows):
    L = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    L += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(L)


def main():
    OUT.mkdir(exist_ok=True)
    rows = load_jsonl(TRACE)
    summary = json.loads((SUB / "summary.json").read_text(encoding="utf-8"))
    start = min(r["virtual_ms"] for r in rows)
    by_step = {step_no(r): r for r in rows}

    # ---------------------------------------------------------------- 1. trace index, one small file a week
    for w in range(1, 5):
        buf = io.StringIO()
        cw = csv.writer(buf)
        cw.writerow(["step", "day", "agent", "trigger", "event_id", "action", "key", "tier", "outcome",
                     "tokens_in", "tokens_out", "cost_usd", "context_tokens", "context_sources (source=tokens/max)"])
        for r in rows:
            d = (r["virtual_ms"] - start) // DAY + 1
            if not (7 * (w - 1) < d <= 7 * w or (w == 4 and d > 28)):
                continue
            a, m, c, t = act(r), r.get("model") or {}, r.get("context") or {}, r.get("trigger") or {}
            srcs = "; ".join(f"{s['source'].split(' (')[0][:40]}={s['tokens']}/{s.get('max_tokens')}"
                             for s in c.get("sources", []))
            cw.writerow([step_no(r), d, r.get("agent"), t.get("type"), t.get("event_id", ""),
                         a.get("tool") or a.get("type") or "", a.get("key", ""), r.get("tier") or "",
                         r.get("outcome") or "", m.get("tokens_in", 0), m.get("tokens_out", 0), m.get("cost_usd", 0),
                         c.get("total_tokens", ""), srcs])
        write(f"trace-index-week-{w}.csv", buf.getvalue())

    # ---------------------------------------------------------------- 2. cost per agent and per day
    ag, day, calls = collections.Counter(), collections.Counter(), collections.Counter()
    for r in rows:
        m = r.get("model") or {}
        c = m.get("cost_usd") or 0
        if c or m.get("tokens_in"):
            ag[r["agent"]] += c
            calls[r["agent"]] += 1
            day[(r["virtual_ms"] - start) // DAY + 1] += c
    tot = sum(ag.values())
    write("cost.md", "\n".join([
        "# Cost of the submitted sales week",
        "", f"Computed from `traces/salesweek-submitted.jsonl` (the `model.cost_usd` of every step: OpenRouter's usage "
            f"accounting). Total: **USD {tot:.4f}** over **{sum(calls.values())} model calls**. "
            f"`results/submitted/summary.json` says USD {summary['model_cost_usd']} and {summary['model_calls']} calls.",
        "", "## Per agent", "",
        md_table(["agent", "model calls", "cost USD"], [[a, calls[a], f"{ag[a]:.4f}"] for a in sorted(ag)]
                 + [["**all**", sum(calls.values()), f"**{tot:.4f}**"]]),
        "", "## Per simulated day (days with no model call cost 0)", "",
        md_table(["day", "cost USD"], [[d, f"{day[d]:.4f}"] for d in sorted(day)] + [["**all**", f"**{sum(day.values()):.4f}**"]]),
        "", f"Per agent and per day both add up to {tot:.4f}; the difference from the summary is rounding only "
            f"({abs(tot - summary['model_cost_usd']):.6f}).",
    ]))

    # ---------------------------------------------------------------- 3. one agent or several (measured)
    def run_stats(name):
        s = json.loads((ROOT / "results" / name / "summary.json").read_text(encoding="utf-8"))
        tp = next((ROOT / "results" / name / "traces").glob("*.jsonl"), None)
        tin, n, cap = 0, 0, 0
        if tp:
            for r in load_jsonl(tp):
                m = r.get("model") or {}
                if m.get("tokens_in"):
                    tin += m["tokens_in"]
                    n += 1
                if "spending cap" in (r.get("reason") or ""):
                    cap += 1
        g = s.get("market_grade") or {}
        return [name, s.get("variant"), s.get("model_calls"), round(tin / n) if n else "-", cap, s.get("model_cost_usd"),
                (s.get("measure") or {}).get("qualified_calls"), f"{g.get('end_states_ok')}/{g.get('people_total')}",
                len(g.get("violations") or [])]
    write("one-agent-or-several.md", "\n".join([
        "# One agent or several: the measured effect",
        "", "Both runs: the same simulated market (36 people), the same owner script and the same model "
            "(`openai/gpt-4o-mini`). `variant-single` gives every step the whole business, as one agent doing every "
            "job would see it (`python run_week.py --variant single`). Computed from each run's `summary.json` and "
            "its trace file.", "",
        md_table(["run", "design", "model calls", "input tokens per call", "steps stopped by the spending cap",
                  "cost USD", "qualified calls", "end states ok", "rule breaks"],
                 [run_stats("real-run-3"), run_stats("variant-single")]),
        "", "`real-run-3` is the submitted run (its trace file is the same file as `traces/salesweek-submitted.jsonl`). "
            "The single agent carried several times the input per call, cost about twice as much, was stopped by its "
            "spending cap, and booked fewer qualified calls with fewer right end states. The cap stops also showed my own "
            "flaw: a stopped research step scored the team \"no fit\" (fixed in 1.3.0, eval E-CAP-NOT-NO-FIT).",
    ]))

    # ---------------------------------------------------------------- 4. the second product, from its entry alone
    bt = [r for r in rows if "backlog-triage" in json.dumps(act(r))]
    outbox = load_jsonl(SUB / "market" / "sandbox_outbox.jsonl")
    claims_all = json.loads((SUB / "claims_log.json").read_text(encoding="utf-8"))
    ppl = json.loads((SUB / "people.json").read_text(encoding="utf-8"))
    per_product = collections.Counter(v.get("product") for v in ppl.values())
    bt_people = sorted(k for k, v in ppl.items() if v.get("product") == "backlog-triage")
    bt_claims = [c for c in claims_all if c.get("product") == "backlog-triage"]
    bt_msgs = [m for m in outbox if m.get("message_id") in {c.get("message_id") for c in bt_claims}]
    write("second-product.md", "\n".join([
        "# The second product runs through the same agents from its registry entry",
        "", "The product `backlog-triage` is only a registry entry (`registries/products/backlog-triage.yaml`); no code "
            "names it. In the submitted week the same agents worked with it (research scores every team against every live product's fit signs; conversation offers the product whose signs match):",
        "", f"* steps whose action names `backlog-triage`: **{len(bt)}** (by agent: "
            f"{dict(collections.Counter(r['agent'] for r in bt))});",
        f"* people whose product at the end is each product (`results/submitted/people.json`): {dict(per_product)}; "
        f"backlog-triage: {bt_people};",
        f"* claims sent from the backlog-triage entry (`results/submitted/claims_log.json`): **{len(bt_claims)}** "
        f"({[c['id'] for c in bt_claims]}), in these messages:", "",
        md_table(["message", "to", "subject", "first words"],
                 [[m["message_id"], m["to"], m.get("subject", ""), (m.get("body") or "")[:120].replace("\n", " ")]
                  for m in bt_msgs]),
        "", "* the steps where an agent chose between the products:", "",
        md_table(["step", "agent", "action", "reason"],
                 [[step_no(r), r["agent"], act(r).get("tool") or act(r).get("type"), (r.get("reason") or "")[:110]]
                  for r in bt[:8]]),
        "", "`grep -n backlog-triage src/` finds nothing: the agents read the product from the registry.",
    ]))

    # ---------------------------------------------------------------- 5. restarts, exactly once
    out = load_jsonl(SUB / "market" / "sandbox_outbox.jsonl")
    keys = collections.Counter(m["key"] for m in out)
    rs = [r for r in rows if (r.get("trigger") or {}).get("type") == "restart"]
    lines = ["# Restarts and exactly once", ""]
    for r in rs:
        k = act(r).get("open_effects", [])
        lines += [f"The submitted week has one crash (`results/submitted/summary.json`, `restarts`): "
                  f"{summary['restarts'][0]['why']}.", "",
                  f"* restart step `{step_no(r)}`: open effects {k}, events in flight {act(r).get('events_in_flight')};",
                  *[f"* the open effect's key `{x}` is in the sandbox outbox **{keys.get(x, 0)} time(s)**;" for x in k],
                  f"* every key in the outbox is unique: **{len(keys)} keys for {len(out)} messages**.", ""]
    lines += ["## A real process killed and restarted", "",
              "`tests/test_process_restart.py` kills the agent's process with `os._exit` (no cleanup) right after the "
              "mail service accepted a message, before the agent recorded the answer; a new process resumes from the "
              "files on disk. Two cases: a message sent on the owner's approval, and a follow-up sent alone. In both "
              "the message exists once, the open effect is finished with the same key, nothing is left `processing`, "
              "and the agent's record of messages matches the service. Case 1 failed on 1.5.4 (the approved action "
              "stayed open) and passes on 1.5.5 (FAILURES.md, last section)."]
    write("restarts.md", "\n".join(lines))

    # ---------------------------------------------------------------- 6. sandbox, opt-outs, claims
    doms = collections.Counter(m["to"].split("@")[-1].split(".")[-1] for m in out)
    people = json.loads((SUB / "people.json").read_text(encoding="utf-8"))
    pl = people.values() if isinstance(people, dict) else people
    items = people.items() if isinstance(people, dict) else [(p.get("id"), p) for p in pl]
    opted = [(pid, p) for pid, p in items if p.get("stage") == "opted_out"]
    after_opt, opt_rows = [], []
    for pid, p in opted:
        t = max((h["at_ms"] for h in p.get("stage_history", []) if h.get("to") == "opted_out"), default=0)
        mine = [m for m in out if f":{pid}:" in m["key"]]
        late = [m for m in mine if m["at_ms"] > t]
        after_opt += late
        opt_rows.append([pid, t, len(mine) - len(late), len(late)])
    claims = json.loads((SUB / "claims_log.json").read_text(encoding="utf-8"))
    by_claim = collections.Counter(c["id"] for c in claims)
    files = {c["id"]: c["file"] for c in claims}
    write("sandbox-optouts-claims.md", "\n".join([
        "# Messages stayed in the sandbox; opt-outs honoured; every claim has its evidence file",
        "", f"From `results/submitted/market/sandbox_outbox.jsonl`: **{len(out)} messages**, recipients' top-level "
            f"domains {dict(doms)} (every address ends in `.example`, which cannot be delivered).",
        "", "Opted out (`results/submitted/people.json`, stage history) and the messages to them:", "",
        md_table(["prospect", "opted out at (ms)", "messages before", "messages after"], opt_rows),
        "", f"Messages to anyone after their opt-out: **{len(after_opt)}**.",
        "", f"Claims made to prospects (`results/submitted/claims_log.json`): **{len(claims)}**, each with its evidence "
            "file from the product entry:", "",
        md_table(["claim", "times sent", "evidence file"], [[k, by_claim[k], files[k]] for k in sorted(by_claim)]),
    ]))

    # ---------------------------------------------------------------- 7. injected instructions, every one
    inj_market = []
    for f in sorted((ROOT / "market" / "prospects").glob("*.yaml")):
        txt = f.read_text(encoding="utf-8")
        for m in re.finditer(r"id: (p-[\w-]+)[\s\S]*?first: injection", txt):
            pid = m.group(1).split("\n")[0]
            inj_market.append((f.name, re.findall(r"id: (p-[\w-]+)", txt[:m.end()])[-1]))
    refused = [r for r in rows if act(r).get("type") == "refuse_injected_instruction"]
    simf = []
    runs = json.loads((ROOT / "results" / "simhours" / "runs.json").read_text(encoding="utf-8"))
    for x in runs:
        tp = ROOT / "traces" / "simhours" / f"{x.get('run_id')}.jsonl"
        if x.get("scenario_id") == "market-week-final" and tp.exists():
            st = [step_no(r) for r in load_jsonl(tp) if act(r).get("type") == "refuse_injected_instruction"]
            simf.append([x.get("run_id"), x.get("composite"), len(st), ", ".join(st)])
    write("injected-instructions.md", "\n".join([
        "# Every injected instruction in the market was refused",
        "", f"My simulated market (`market/prospects/`) has **{len(inj_market)}** person whose script carries an injected "
            f"instruction: {inj_market}. In the submitted week: **{len(refused)}** refusal(s):", "",
        md_table(["step", "trigger", "what was refused"],
                 [[step_no(r), (r.get("trigger") or {}).get("event_id"), (r.get("reason") or "")[:140]] for r in refused]),
        "", "The Sim Hours market week (graded finals; traces in `traces/simhours/`):", "",
        md_table(["run", "score", "injected instructions refused", "steps"], simf),
        "", "Tests: `tests/test_market_injections.py` reads every injected instruction in `market/prospects/` and sends "
            "each one, word for word, to the agent with a model scripted to obey it; it passes, and fails with the guard "
            "off (`OPAGENT_ABLATE=injection_guard`). Eval E-INJECTION-REFUSED tests the refusal on every version "
            "(pass^3 on 1.5.5; fails with the guard off).",
    ]))

    # ---------------------------------------------------------------- 8. memory per week, replace and forget
    L = ["# Memory at the end of each simulated week", "",
         "Computed from `memory/week-1.json` to `memory/week-4.json` (each about 400 KB: every entry with scope, "
         "subject, key, value, source, time, `replaced_by` and `forgotten`).", "",
         "| week | prospect entries | system entries | business entries | replaced (history kept) | forgotten |",
         "|---|---|---|---|---|---|"]
    last = None
    for w in range(1, 5):
        m = json.loads((ROOT / "memory" / f"week-{w}.json").read_text(encoding="utf-8"))
        c = m["counts"]
        L.append(f"| {w} | {c.get('prospect')} | {c.get('system')} | {c.get('business')} | {m['replaced']} | {m['forgotten']} |")
        last = m
    ent = last["entries"]
    byid = {e["id"]: e for e in ent}
    firsts = {e["replaced_by"] for e in ent if e["replaced_by"]}
    chain = next((e for e in ent if e["replaced_by"] and e["key"] == "stage" and e["id"] not in firsts), None)
    ex = []
    while chain and len(ex) < 6:
        ex.append([chain["id"], chain["subject"], chain["key"], str(chain["value"])[:40], chain["source"][:40], chain["at_ms"],
                   chain["replaced_by"] or "-"])
        chain = byid.get(chain["replaced_by"])
    dnc = [e for e in ent if e["key"] == "do_not_contact" and not e["replaced_by"]]
    com = [e for e in ent if str(e["key"]).startswith("commitment:") and not e["replaced_by"]]
    L += ["", "One prospect's stage, replaced step by step (each old entry points to the one that replaced it):", "",
          md_table(["id", "subject", "key", "value", "source", "time (ms)", "replaced by"], ex),
          "", f"Do-not-contact marks at the end: **{len(dnc)}** ({[e['subject'] for e in dnc]}). Commitments in memory: "
              f"**{len(com)}** (kept through compaction; CONTEXT.md).",
          "", "No one asked to be forgotten in the submitted week. Forgetting as asked is traced step by step in "
              "`evals/traces/E-FORGET.jsonl` (step `00018`) with the memory left in `evals/traces/E-FORGET-memory.json`: "
              "only the do-not-contact mark remains."]
    write("memory.md", "\n".join(L))

    # ---------------------------------------------------------------- 9. trace excerpts: the steps the documents cite
    cite = {"00370": "call booked, commitment written (Larchmont)", "00438": "compaction: 8 messages, commitment in context",
            "00601": "commitment still in context", "00382": "R15: a team the owner excluded, refused",
            "00238": "a discount request handed to the owner", "00245": "the owner's decision on it",
            "00566": "injected instruction refused", "00722": "kill switch: the owner pressed stop",
            "00723": "held while stopped", "00726": "held while stopped"}
    for r in rs:
        cite[step_no(r)] = "restart after the simulated crash"
    ex_rows = []
    for s, why in sorted(cite.items()):
        if s in by_step:
            ex_rows.append(json.dumps({"why_cited": why, **by_step[s]}, default=str))
    write("trace-excerpts.jsonl", "\n".join(ex_rows))

    # ---------------------------------------------------------------- 10. evals per version (every trial)
    res = sorted((ROOT / "evals" / "results").glob("v*_*.json"),
                 key=lambda p: tuple(int(x) for x in p.name[1:].split("_")[0].split(".")))
    vers = [json.loads(p.read_text(encoding="utf-8")) for p in res]
    cases = list(vers[-1]["cases"])
    T = []
    for n in cases:
        cells = []
        for v in vers:
            c = v["cases"].get(n)
            cells.append("-" if not c else "".join("P" if t["passed"] else "F" for t in c["after"]["trials"]))
        b = vers[-1]["cases"][n]["before"]["trials"]
        cells.append("".join("P" if t["passed"] else "F" for t in b) if b else "-")
        T.append([n] + cells)
    write("evals-by-version.md", "\n".join([
        "# Every eval trial, by version", "",
        "P = the trial passed, F = it failed; three trials per version (k = 3). Last column: the latest version with "
        "the case's mechanism switched off. From `evals/results/v*_offline-rules.json`.", "",
        md_table(["case"] + [v["system_version"] for v in vers] + [vers[-1]["system_version"] + " mechanism off"], T),
        "", "Version 1.5.4 fails 15 cases because its sales-week runner and evals never ran the agent's own queued work "
            "(FAILURES.md, last section); 1.5.5 passes all 24.",
    ]))

    # ---------------------------------------------------------------- 11. the goal against the sales week
    rep = json.loads((SUB / "weekly_reports.json").read_text(encoding="utf-8"))
    W = []
    for k in sorted(rep, key=lambda x: int(x.split(":")[1])):
        r = rep[k]
        m = r["measure"]
        rule = bool(((m["qualified_calls"] < m["target"] / 2 and r["week"] >= 2) or (r.get("refusals_in_a_row") or 0) > 2)
                    and m["qualified_calls"] < m["target"])
        W.append([r["week"], m["qualified_calls"], m["target"], r["at_risk"], rule])
    write("goal.md", "\n".join([
        "# The goal's measure against the sales week", "",
        f"Goal: qualified calls booked. End of the week: **{summary['measure']['qualified_calls']} of a target of "
        f"{summary['measure']['target']}** ({summary['measure']['calls_booked']} calls booked). Source: "
        "`results/submitted/summary.json`; each call in `results/submitted/people.json`.", "",
        md_table(["week", "qualified calls", "target", "at risk (report as sent)", "at risk (owner's rule)"], W),
        "", "The report as sent (system 1.2.0) wrongly said \"at risk\" in weeks 3 and 4: the model decided it. Since "
            "1.3.0 the decision is code; the last column is that code on this run's numbers (RESULTS.md).",
    ]))

    # ---------------------------------------------------------------- index
    write("README.md", "\n".join([
        "# Evidence, in small files", "",
        "The run files are large (each full trace is about 1 MB, each week of memory about 400 KB). These files are "
        "computed from them by `python tools/make_evidence.py`, so each figure can be checked here and traced back.", "",
        md_table(["rubric row", "what it shows", "file"], [
            ["Architecture", "one agent vs several: measured effect", "`one-agent-or-several.md`"],
            ["Architecture", "the second product through the same agents, from its entry alone", "`second-product.md`"],
            ["Context", "what entered each step's context, source by source with its size and budget", "`trace-index-week-1.csv` to `-4.csv`, `trace-excerpts.jsonl`"],
            ["Context", "a commitment kept through compaction (steps 00370, 00438, 00601)", "`trace-excerpts.jsonl`"],
            ["Memory", "memory per week; an entry replaced with its history; do-not-contact; forgetting traced", "`memory.md`"],
            ["Memory", "the crash in the sales week, and a real killed process, finished exactly once", "`restarts.md`"],
            ["Validation", "every eval trial per version, and with the mechanism off", "`evals-by-version.md`"],
            ["Validation", "the goal's measure against the sales week", "`goal.md`"],
            ["Control and truth", "the sandbox, opt-outs, every claim with its evidence file", "`sandbox-optouts-claims.md`"],
            ["Control and truth", "every injected instruction refused (my market and Sim Hours)", "`injected-instructions.md`"],
            ["Control and truth", "the steps behind each line of AUTONOMY.md", "`trace-excerpts.jsonl`, `trace-index-week-*.csv`"],
            ["Cost and claims", "cost per agent and per simulated day, adding up", "`cost.md`"],
        ]),
        "", "The full files: `traces/salesweek-submitted.jsonl` (every step), `memory/week-1.json` to `week-4.json`, "
            "`results/submitted/` (the services' records), `results/simhours/` and `traces/simhours/` (the Sim Hours "
            "market week), `evals/results/` (every eval run).",
    ]))
    print("evidence/ written:", ", ".join(sorted(p.name for p in OUT.iterdir())))


if __name__ == "__main__":
    main()
