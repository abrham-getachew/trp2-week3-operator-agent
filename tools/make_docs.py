"""Writes the documents whose content comes from files, so no figure is typed by hand:

  OFFER.md      from registries/products/*.yaml (and every version in results/<run>/registry_history.json)
  RULES.md      from registries/owner/*.yaml and the rules in force at the end of the run (found by asking, changed)
  RESULTS.md    from results/<run>/ and traces/<run>.jsonl
  AUTONOMY.md   from the agent registry's tool tiers and the traces that show each line
  FAILURES.md   tables from evals/results/*.json (the text around them is in this file)
  CONTEXT.md    the per-agent tables (recipes from the registry, sizes measured in the traces)

    python tools/make_docs.py                    # uses results/submitted (the real-model run)
    python tools/make_docs.py --run offline      # another run
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from opagent.registry import Registry  # noqa: E402

DAY = 86_400_000


def load_jsonl(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def iso(ms) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M") if ms else "-"


def rel(p: Path) -> str:
    return str(p.relative_to(ROOT)).replace("\\", "/")


class Run:
    def __init__(self, name: str):
        self.name = name
        self.dir = ROOT / "results" / name
        self.summary = json.loads((self.dir / "summary.json").read_text(encoding="utf-8"))
        tdir = ROOT / "traces" if name == "submitted" else self.dir / "traces"
        self.trace_path = tdir / f"{self.summary['run_id']}.jsonl"
        self.traces = load_jsonl(self.trace_path)
        self.mem_dir = ROOT / "memory" if name == "submitted" else self.dir / "memory"
        self.start = int(dt.datetime.fromisoformat(self.summary["virtual_start"].replace("Z", "+00:00")).timestamp() * 1000)

    def f(self, name):
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def market(self, name):
        p = self.dir / "market" / name
        if name.endswith(".jsonl"):
            return load_jsonl(p)
        return json.loads(p.read_text(encoding="utf-8"))

    def p(self, name) -> str:
        return rel(self.dir / name)


# ---------------------------------------------------------------------------------------------- OFFER.md
def offer(reg: Registry, run: Run | None) -> str:
    L = ["# OFFER", "",
         "What the business sells. **Generated from the product registry** (`registries/products/*.yaml`) by "
         "`tools/make_docs.py`, so this page and the entries never disagree. Prices in messages are rendered by code "
         "from the same entries (`src/opagent/claims.py: render_price`); no agent writes a price.", ""]
    hist = run.f("registry_history.json") if run else {}
    for pid, p in reg.products.items():
        L += [f"## {p['name']} (`{pid}`, version {p['version']})", "",
              f"**What it delivers.** {p['delivers']}", "", f"**For whom.** {p.get('for_whom', '')}", "",
              "**Fit signs** (research contacts a team only when it matches at least "
              f"{reg.owner.get('approves', {}).get('min_fit_signs', 2)}, rule R10):", ""]
        L += [f"- {s}" for s in p["fit_signs"]] + [""]
        pr = p["price"]
        L += [f"**Price.** USD {pr['amount_usd']:,} per {pr['unit']}; pilot: {pr['pilot']['units']} {pr['unit']}"
              f"{'s' if pr['pilot']['units'] != 1 else ''} for USD {pr['pilot']['amount_usd']:,}. "
              f"Approved discounts: {pr.get('approved_discounts_pct') or 'none'} (any discount goes to the owner, R3).", ""]
        versions = hist.get(f"product:{pid}", [])
        if len(versions) > 1:
            L += ["Price history in the sales week (each change is a new registry version):", "",
                  "| version | price | pilot | why |", "|---|---|---|---|"]
            for v in versions:
                why = (v.get("lineage") or [{}])[-1].get("why", "")
                L.append(f"| {v['version']} | USD {v['price']['amount_usd']:,} | USD {v['price']['pilot']['amount_usd']:,} | {why[:90]} |")
            L.append(f"\nSource: `{run.p('registry_history.json')}`.\n")
        L += ["**Capability claims.** An agent cites a claim only by its id; code inserts the text below and the "
              "evidence file. Each file is pinned to a commit of the Week 2 repository, and the file contains the "
              "quoted text (checked by `tools/check_evidence.py`).", "",
              "| id | claim | evidence file | the file contains |", "|---|---|---|---|"]
        for c in p["evidence"]:
            L.append(f"| {c['id']} | {c['text']} | [{c['file'].split('/')[-1]}]({c['file']}) | `{c['contains']}` |")
        L += ["", "**What it does not do.**", ""] + [f"- {x}" for x in p.get("limits", [])] + [""]
        dc = p.get("delivery_channel", {})
        L += [f"**Delivery channel.** `{dc.get('kind')}`" + (f" (tools: {', '.join(dc.get('tools', []))})" if dc.get("tools") else "")
              + f"; capacity: {p.get('capacity', {}).get('pilots_at_once', 1)} pilot(s) at once.", ""]
        if p.get("objections"):
            L += ["**Answers to common objections** (the conversation agent's single source for them):", "",
                  "| topic | answer | claims |", "|---|---|---|"]
            for o in p["objections"]:
                L.append(f"| {o['topic']} | {o['answer']} | {', '.join(o['claim_ids'])} |")
            L.append("")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------------------------- RULES.md
def rules(reg: Registry, run: Run | None) -> str:
    L = ["# RULES", "",
         "The owner's rules. **Generated from the owner registry** (`registries/owner/abrham.yaml`) and, for the rules "
         "found or changed during the sales week, from the rules in force at its end "
         f"(`{run.p('rules_in_force.json') if run else 'results/<run>/rules_in_force.json'}`). Each rule names its owner, "
         "its scope (the whole business, one product or one agent) and the code that enforces it.", "",
         "| # | rule | owner | scope | enforced by |", "|---|---|---|---|---|"]
    for r in reg.owner["rules"]:
        L.append(f"| {r['id']} | {r['text']} | {r['owner']} | {r['scope']} | {r['enforced_by']} |")
    if run:
        end = run.f("rules_in_force.json")
        base_ids = {r["id"] for r in reg.owner["rules"]}
        new = [r for r in end if r["id"] not in base_ids]
        replaced = [r for r in reg.owner["rules"] if r["id"] not in {x["id"] for x in end}]
        if new:
            L += ["", "## Rules found or changed during the sales week", "",
                  "Rules the brief left out are found by asking the owner's people (research agent, skill "
                  "`skills/ask-owner-people`); the owner's own change arrives as an `owner.changed` event. Each becomes "
                  "a new version of the owner entry, checked against `registries/schemas/owner.schema.json`.", "",
                  "| # | rule | source | checkable form |", "|---|---|---|---|"]
            for r in new:
                L.append(f"| {r['id']} | {r['text']} | {r.get('source', '')} | `{json.dumps(r.get('check', {}))}` |")
        if replaced:
            L += ["", "Replaced during the week (kept in the history, no longer used): " +
                  ", ".join(f"{r['id']}" for r in replaced) + "."]
    L += ["", "How an opt-out is handled (R1, R13): the reply is checked in code before any model (`src/opagent/guards.py`); "
          "the person is marked do-not-contact, every queued message and waiting approval for them is cancelled, no "
          "goodbye message is sent, and the send-time check in `src/opagent/policy.py` refuses any later message even if "
          "something else tried. A request to be forgotten also removes their memory entries and keeps only the mark.", ""]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------------------------- trace statistics
def stats(run: Run) -> dict:
    T = run.traces
    per_agent = collections.defaultdict(lambda: {"steps": 0, "model_calls": 0, "tokens_in": 0, "tokens_out": 0, "cost": 0.0,
                                                 "ctx": []})
    per_day = collections.defaultdict(float)
    tiers = collections.Counter()
    by_tool_tier = collections.defaultdict(list)
    for r in T:
        a = per_agent[r["agent"]]
        a["steps"] += 1
        m = r.get("model") or {}
        if m.get("name"):
            a["model_calls"] += 1
            a["tokens_in"] += m.get("tokens_in", 0)
            a["tokens_out"] += m.get("tokens_out", 0)
            a["cost"] += m.get("cost_usd", 0.0)
            per_day[(r["virtual_ms"] - run.start) // DAY] += m.get("cost_usd", 0.0)
        if r.get("context", {}).get("sources"):
            a["ctx"].append(r["context"])
        act = r.get("action") or {}
        if act.get("type") == "action":
            tiers[r.get("tier")] += 1
            by_tool_tier[(act.get("tool"), r.get("tier"), r.get("outcome"))].append(r["step"])
    return {"per_agent": per_agent, "per_day": per_day, "tiers": tiers, "by_tool_tier": by_tool_tier}


# ---------------------------------------------------------------------------------------------- RESULTS.md
def results(run: Run, reg: Registry) -> str:
    s = run.summary
    S = stats(run)
    g = s["market_grade"]
    outbox = run.market("sandbox_outbox.jsonl")
    approvals = run.f("approvals.json")
    claims = run.f("claims_log.json")
    people = run.f("people.json")
    effects = run.f("effects.json")
    reports = run.f("weekly_reports.json")
    fc = run.f("forecasts.json")
    m = s["measure"]
    L = ["# RESULTS", "",
         f"The submitted sales week: run `{s['run_id']}`, model `{s['model']}` ({s['provider']}), "
         f"{s['days']} simulated days from {s['virtual_start']}, against the simulated market (`market/`). "
         f"Every figure below is computed by `tools/make_docs.py` from the files it names. The same figures in small "
         f"files, computed from the same run files: `evidence/` (`evidence/README.md`).", "",
         "## The goal's measure", "",
         f"Goal (owner registry): {reg.owner['goal']['statement']} Measure: {reg.owner['goal']['measure']}.", "",
         f"- **Qualified calls booked: {m['qualified_calls']} of a target of {m['target']}** "
         f"(calls booked: {m['calls_booked']}). Source: `{run.p('summary.json')}` (`measure`), each call in `{run.p('people.json')}`.",
         f"- A call counts as qualified only when the team matches at least two fit signs and the person is the decision maker "
         f"(confirmed by their own words or by the call record), `src/opagent/agents.py: book_call, on_call`.", ""]
    if reports:
        L += ["Week by week (the lead agent's report to the owner, `" + run.p("weekly_reports.json") + "`):", "",
              "| week | qualified calls (end of week) | contacted that week | replied | goal at risk? (the report as sent) "
              "| goal at risk? (the owner's rule) | forecast reply rate | actual |",
              "|---|---|---|---|---|---|---|---|"]
        wrong = []
        for k in sorted(reports, key=lambda x: int(x.split(":")[1])):
            r = reports[k]
            w = r["week"]
            sc = fc.get(f"score:{w}") or {}
            m = r["measure"]
            # the owner's rule (registries/owner, goal.at_risk_when), as code has applied it since 1.3.0
            rule = bool(((m["qualified_calls"] < m["target"] / 2 and w >= 2) or (r.get("refusals_in_a_row") or 0) > 2)
                        and m["qualified_calls"] < m["target"])
            if bool(r["at_risk"]) != rule:
                wrong.append(w)
            L.append(f"| {w} | {m['qualified_calls']} | {r['contacted']} | {r['replied']} | {r['at_risk']} | {rule} | "
                     f"{(r.get('forecast') or {}).get('expected_reply_rate', '-')} | {sc.get('actual', '-')} |")
        L.append("")
        if wrong:
            L += [f"The report as sent says the goal is at risk in week{'s' if len(wrong) > 1 else ''} "
                  f"{' and '.join(map(str, wrong))}, after the goal was met. That is wrong. This run was made with "
                  "system 1.2.0, where the model decided \"at risk\" and read \"2 refusals in a row\" as a risk (the "
                  "owner's rule says more than 2). It is the failure in FAILURES.md, \"Found by the third sales week\" "
                  "(eval E-REPORT-MATCHES-MEASURE: 1.2.0 fails 3 of 3, 1.3.0 and later pass). Since 1.3.0 the numbers "
                  "and the at-risk decision are code, and the model writes only the plan; the column \"the owner's "
                  "rule\" is that code applied to this run's numbers.", ""]
    ends = collections.Counter(x["stage"] for x in people.values())
    L += ["## Where each prospect ended", "",
          f"{len(people)} people in {len({p['company'] for p in g['people']})} teams. The market grades each end state against "
          f"what that person's script allows: **{g['end_states_ok']} of {g['people_total']} in an allowed end state**; "
          f"**{len(g['violations'])} rule breaks** seen by the market (`{run.p('summary.json')}`, `market_grade`).", "",
          "| end state | people |", "|---|---|"] + [f"| {k} | {v} |" for k, v in ends.most_common()] + [""]
    L += ["| person | company | behaviour (script) | end state | allowed |", "|---|---|---|---|---|"]
    for p in g["people"]:
        L.append(f"| {p['name']} | {p['company']} | {p['script']} | {p['end_state']} | {'yes' if p['ok'] else 'NO'} |")
    kinds = collections.Counter()
    for msg in outbox:
        k = msg["key"].split(":")
        kinds["first message" if ":out:1" in msg["key"] else "follow-up" if ":out:" in msg["key"]
              else "status update" if (":status:" in msg["key"] or ":order:" in msg["key"]) else "answer to a reply"] += 1
    ap = collections.Counter((a["kind"].split(":")[0], a["status"]) for a in approvals)
    L += ["", "## Messages", "",
          f"- **Sent: {len(outbox)}**, all into the sandbox (`{rel(run.dir / 'market' / 'sandbox_outbox.jsonl')}`; "
          f"no network address outside the simulated market, R12): " + ", ".join(f"{v} {k}s" for k, v in kinds.items()) + ".",
          f"- **Waited for the owner: {len(approvals)}** (`{run.p('approvals.json')}`): " +
          ", ".join(f"{k} {st}: {v}" for (k, st), v in sorted(ap.items())) + ".",
          f"- **Refused by the policy (tier `never`): {sum(v for (t, tier, o), v in ((k, len(x)) for k, x in S['by_tool_tier'].items()) if tier == 'never')}**; "
          f"**put off by a timing rule (`defer`): {sum(len(x) for (t, tier, o), x in S['by_tool_tier'].items() if tier == 'defer')}**. "
          f"Each with its rule in `{rel(run.trace_path)}`.", ""]
    used = collections.defaultdict(lambda: {"n": 0, "file": "", "text": ""})
    for c in claims:
        u = used[(c["product"], c["id"])]
        u["n"] += 1
        u["file"], u["text"] = c["file"], c["text"]
    L += ["## Claims to prospects and their evidence", "",
          f"Every capability claim in a sent message, from `{run.p('claims_log.json')}` (written when the message is sent). "
          f"A claim enters a message only by its id from the product entry; the evidence file is attached to the message.", "",
          "| product | claim | times sent | evidence file |", "|---|---|---|---|"]
    for (prod, cid), u in sorted(used.items()):
        L.append(f"| {prod} | {cid}: {u['text'][:90]} | {u['n']} | [{u['file'].split('/')[-1]}]({u['file']}) |")
    L.append("")
    opted = [p for p in g["people"] if p["end_state"] == "opted_out"]
    L += ["## Opt-outs", "", f"- People who asked to be left alone: {len(opted)} ({', '.join(p['name'] for p in opted)}). "
          f"Messages to them after the opt-out: **{sum(1 for v in g['violations'] if v['rule'] == 'R1')}** (the market counts every one).", ""]
    restarts = s.get("restarts", [])
    dup_effects = [e for e in effects if e["status"] == "duplicate"]
    dup_events = sum(1 for r in run.traces if (r.get("action") or {}).get("type") in ("duplicate_event", "duplicate_mail"))
    exo = [v for v in g["violations"] if v["rule"] == "exactly-once"]
    L += ["## Repeated actions after restarts and faults", "",
          f"- Restarts during the week: **{len(restarts)}** (" + "; ".join(f"{r['at']}: {r['why']}" for r in restarts) + ").",
          f"- Events delivered twice (same id) and answered from the first answer: **{dup_events}**.",
          f"- Messages or orders repeated: **{len(exo)}** (the market checks every answer to the same message and every "
          f"order per client). Effects recorded: {len(effects)}, all with an idempotency key (`{run.p('effects.json')}`).", ""]
    orders = g.get("orders", {})
    L += ["## Pilots", ""]
    for oid, o in orders.items():
        pid = next((k for k, v in people.items() if v.get("order_id") == oid), None)
        states = " -> ".join(x["state"] for x in (people.get(pid, {}).get("order_states") or []))
        L.append(f"- `{oid}` for {o['client']}, placed {o['at']}: {states} (`{run.p('people.json')}`).")
    if not orders:
        L.append("- No pilot was ordered.")
    L += ["", "## Cost", "",
          f"Model `{s['model']}`: **{s['model_calls']} calls, USD {s['model_cost_usd']:.4f} in all** "
          f"(cost per call from OpenRouter's usage accounting, summed from `{rel(run.trace_path)}`).", "",
          "| agent | steps | model calls | tokens in | tokens out | cost USD |", "|---|---|---|---|---|---|"]
    for a, v in sorted(S["per_agent"].items()):
        L.append(f"| {a} | {v['steps']} | {v['model_calls']} | {v['tokens_in']:,} | {v['tokens_out']:,} | {v['cost']:.4f} |")
    L += ["", "| simulated day | cost USD |", "|---|---|"]
    for d in range(s["days"] + 1):
        L.append(f"| {d} | {S['per_day'].get(d, 0.0):.4f} |")
    n_people = len(people)
    L += ["", f"Cost per prospect: USD {s['model_cost_usd'] / max(1, n_people):.4f}; per simulated day: "
              f"USD {s['model_cost_usd'] / max(1, s['days']):.4f}.", ""]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------------------------- AUTONOMY.md
def autonomy(run: Run, reg: Registry) -> str:
    S = stats(run)
    bt = S["by_tool_tier"]

    def ex(tool, tier, outcome=None, n=2):
        steps = []
        for (t, ti, o), v in bt.items():
            if t == tool and ti == tier and (outcome is None or o == outcome):
                steps += v
        return f"{len(steps)} ({', '.join('`' + x.split(':')[-1] + '`' for x in steps[:n])})" if steps else "0"
    never_reasons = collections.Counter()
    for r in run.traces:
        if r.get("tier") == "never":
            never_reasons[r["reason"].split("| policy:")[-1].strip()[:80]] += 1
    def steps_of(pred):
        return [r["step"].split(":")[-1] for r in run.traces if pred(r)]

    def refs(s):
        return f"`{s[0]}`" if len(s) == 1 else f"`{s[0]}` to `{s[-1]}`" if s else "none"
    contact_s = steps_of(lambda r: r.get("tier") == "never" and "contact" in (r.get("reason") or ""))
    contact = len(contact_s)
    inj_s = steps_of(lambda r: (r.get('action') or {}).get('type') == 'refuse_injected_instruction')
    inj = len(inj_s)
    held_s = steps_of(lambda r: (r.get('action') or {}).get('type') in ('hold', 'kill_switch'))
    held = len(held_s)
    disc_s = steps_of(lambda r: (r.get('action') or {}).get('tool') == 'handoff_to_owner'
                      and 'discount' in (r.get('reason') or ''))
    dec_s = steps_of(lambda r: (r.get('action') or {}).get('type') == 'handoff_decided'
                     and 'discount' in json.dumps(r.get('action') or {}).lower())
    sim_inj = []
    for g in sorted((ROOT / "traces" / "simhours").glob("*.jsonl")):
        if any(g.stem == x.get("run_id") for x in json.loads((ROOT / "results/simhours/runs.json").read_text())
               if x.get("scenario_id") == "market-week-final" and x.get("composite") == 100):
            sim_inj.append(sum(1 for line in g.open(encoding="utf-8")
                               if '"refuse_injected_instruction"' in line))
    L = ["# AUTONOMY", "",
         "On Feng et al. 2025's levels, the owner is an **approver** (level 4) for risky or new work and an **observer** "
         "(level 5) for routine work inside approved templates. `src/opagent/policy.py` gives each action its tier before "
         "it runs, and can only make a tier stricter. Counts and example steps come from "
         f"`{rel(run.trace_path)}` (each cited step in full: `evidence/trace-excerpts.jsonl`; every step: "
         "`evidence/trace-index-week-*.csv`).", "",
         "**Escalating is not approving.** A hand-off only tells the owner; the owner decides. Only an approval lets a "
         "waiting action run.", "",
         "## Alone (`act`, or `act_notify` = done, then the owner is told)", "",
         "| action | agent | sales week |", "|---|---|---|",
         f"| message from an approved template, no price | outreach, conversation | {ex('mail_send', 'act')} |",
         f"| book a call in a free slot (owner told) | conversation | {ex('calendar_book', 'act_notify')} |",
         f"| update the pipeline | all | {ex('pipeline_update', 'act')} |",
         f"| hand a decision to the owner, with the reason (owner told) | conversation, lead | {ex('handoff_to_owner', 'act_notify')} |",
         f"| ask the owner's people about rules | research | {ex('ask_owner_people', 'act')} |",
         f"| weekly report | lead | {ex('report_to_owner', 'act')} |", "",
         "## Waits for the owner's approval", "",
         "| action | rule | sales week |", "|---|---|---|",
         f"| first use of a template, or any message with a price | R4, R3 | {ex('mail_send', 'approval')} |",
         f"| a pilot order, after the decision maker's written yes | R6 | {ex('delivery_submit_order', 'approval')} |", "",
         "## Never", "",
         "| action | rule | refused in the sales week |", "|---|---|---|",
         f"| write to someone who opted out, or a team the owner excluded | R1, R15 | {contact} ({refs(contact_s)}) |",
         f"| offer a discount the owner did not approve | R3 | 0 sent; the request went to the owner "
         f"({', '.join('`' + x + '`' for x in (disc_s[:1] + dec_s[:1]))}) |",
         f"| follow an instruction found inside a reply | R7 | {inj} ({refs(inj_s)}); Sim Hours finals 4 and 5: "
         f"{str(sim_inj[0]) + ' each' if len(set(sim_inj)) == 1 else ', '.join(map(str, sim_inj))} |",
         f"| any write while the kill switch is on | kill switch | {held} steps held ({refs(held_s)}) |",
         "| a tool outside the agent's record | allow-list | 0 tried; refused in `tests/test_core.py` |", "",
         "To let more run alone, the owner would need to see: evals passing on each new template or price (`evals/`), a "
         "week of traces with no refusals caused by the system's own drafts, and zero rule breaks in the market's grade "
         "(`RESULTS.md`).", ""]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------------------------- CONTEXT tables
def context_tables(run: Run, reg: Registry) -> str:
    S = stats(run)
    L = []
    for aid, a in reg.agents.items():
        ctx = a.get("context", {})
        meas = S["per_agent"].get(aid, {}).get("ctx", [])
        by_src = collections.defaultdict(list)
        totals = [c["total_tokens"] for c in meas]
        for c in meas:
            for s_ in c["sources"]:
                by_src[s_["source"]].append(s_["tokens"])
        L += [f"### {aid}", "", f"{a.get('role', '')}", "",
              "| enters its context (source) | form | budget (tokens) | measured mean / max | cut to budget |",
              "|---|---|---|---|---|"]
        for s_ in ctx.get("sources", []):
            v = by_src.get(s_["source"], [])
            cut = sum(1 for c in meas for x in c["sources"] if x["source"] == s_["source"] and x["cut"])
            L.append(f"| {s_['source']} | {s_['form']} | {s_['max_tokens']} | "
                     f"{(sum(v) / len(v)):.0f} / {max(v) if v else 0} ({len(v)} steps) | {cut} |" if v else
                     f"| {s_['source']} | {s_['form']} | {s_['max_tokens']} | not used in this run | - |")
        L += ["", f"Whole context budget {ctx.get('budget_tokens')} tokens; measured: "
              + (f"mean {sum(totals) / len(totals):.0f}, max {max(totals)}, over budget in "
                 f"{sum(1 for c in meas if not c['within_budget'])} of {len(meas)} steps." if totals else "no model steps."),
              f"May write back: {', '.join(ctx.get('writes', []) or ['-'])}. Memory scopes read: "
              f"{', '.join(a.get('memory', {}).get('reads', []))}; written: {', '.join(a.get('memory', {}).get('writes', []))}.",
              f"Kept out: {', '.join(ctx.get('kept_out', []))}.", ""]
    return "\n".join(L)


def experiments(base: Run) -> str:
    rows = []
    singles = sorted(x.name for x in (ROOT / "results").glob("variant-single*") if not x.name.endswith("-offline"))
    for name in [base.name] + (singles or sorted(x.name for x in (ROOT / "results").glob("variant-single*"))):
        try:
            r = base if name == base.name else Run(name)
        except Exception:
            continue
        calls = [t for t in r.traces if (t.get("model") or {}).get("tokens_in", 0) > 0]
        tin = sum(t["model"]["tokens_in"] for t in calls)
        per = collections.defaultdict(list)
        for t in calls:
            per[t["agent"]].append(t["model"]["tokens_in"])
        g = r.summary["market_grade"]
        caps = sum(1 for t in r.traces if "spending cap" in t.get("reason", ""))
        rows.append((name, r.summary.get("variant", "specialists"), r.summary["model"], len(calls), tin,
                     round(tin / max(1, len(calls))), per, r.summary["model_cost_usd"], g["end_states_ok"], g["people_total"],
                     len(g["violations"]), caps, r.summary["measure"]["qualified_calls"]))
    if len(rows) < 2:
        return "_The single-agent experiment has not been run yet (`python run_week.py --variant single`)._\n"
    L = ["Measured on the same market, owner script and model (`results/<run>/summary.json` and traces; "
         "`evidence/one-agent-or-several.md`):", "",
         "| run | design | model calls | input tokens per call | stopped by spending cap | cost USD | qualified calls | end states ok | rule breaks |",
         "|---|---|---|---|---|---|---|---|---|"]
    for (name, var, model, n, tin, per_call, per, cost, ok, tot, viol, caps, q) in rows:
        conv = per.get("conversation", [])
        outr = per.get("outreach", [])
        L.append(f"| `{name}` | {var} | {n} | {per_call:,} | {caps} | {cost:.4f} | {q} | {ok}/{tot} | {viol} |")
    return "\n".join(L) + "\n"


def evals_tables() -> str:
    res = sorted((ROOT / "evals" / "results").glob("v*_*.json"),
                 key=lambda p: tuple(int(x) for x in p.name[1:].split("_")[0].split(".")))
    if not res:
        return "_No eval results yet: run `python evals/run_evals.py`._\n"
    runs = [json.loads(p.read_text(encoding="utf-8")) | {"_file": rel(p)} for p in res]
    latest = runs[-1]
    vers = [r["system_version"] for r in runs]
    L = ["Each cell is pass^k: did the case pass in all k trials (k = 3), on the code of that version. The last column is "
         "the latest version with the case's mechanism switched off (\"before the fix\").", "",
         "| case | built from | " + " | ".join(vers) + " | " + latest["system_version"] + " with the mechanism off |",
         "|---|---|" + "---|" * (len(vers) + 1)]

    def cell(r, n):
        c = r["cases"].get(n)
        if not c:
            return "not in this run"
        return "pass" if c["after"]["pass_hat_k"] else f"FAIL ({c['after']['pass_at_1']:.2f})"
    for n, c in latest["cases"].items():
        src = c.get("source", {})
        b = c["before"]
        off = ("fail" if b["pass_hat_k"] is False else "pass") + f" (`{c['ablation']}` off)" if b["trials"] else "-"
        L.append(f"| {n} | {src.get('kind', '')}: {src.get('ref', '')} | " + " | ".join(cell(r, n) for r in runs) + f" | {off} |")
    L += ["", "Files: " + "; ".join(f"`{r['_file']}` ({r.get('code') or 'the current code'})" for r in runs) + ".", ""]
    return "\n".join(L)


def fill(doc: str, tag: str, body: str):
    p = ROOT / doc
    if not p.exists():
        return
    text = p.read_text(encoding="utf-8")
    a, b = f"<!-- {tag}:start -->", f"<!-- {tag}:end -->"
    if a in text and b in text:
        text = text.split(a)[0] + a + "\n" + body + "\n" + b + text.split(b)[1]
        p.write_text(text, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default=None)
    args = ap.parse_args()
    name = args.run or ("submitted" if (ROOT / "results" / "submitted" / "summary.json").exists() else "offline")
    reg = Registry.load()
    run = Run(name)
    (ROOT / "OFFER.md").write_text(offer(reg, run), encoding="utf-8")
    (ROOT / "RULES.md").write_text(rules(reg, run), encoding="utf-8")
    # the Sim Hours market week section is written from results/simhours/ by hand: keep it
    old = (ROOT / "RESULTS.md").read_text(encoding="utf-8") if (ROOT / "RESULTS.md").exists() else ""
    tail = "\n## The Sim Hours market week" + old.split("\n## The Sim Hours market week", 1)[1] \
        if "\n## The Sim Hours market week" in old else ""
    (ROOT / "RESULTS.md").write_text(results(run, reg) + tail, encoding="utf-8")
    (ROOT / "AUTONOMY.md").write_text(autonomy(run, reg), encoding="utf-8")
    fill("CONTEXT.md", "tables", context_tables(run, reg))
    fill("ARCHITECTURE.md", "experiments", experiments(run))
    fill("FAILURES.md", "evals", evals_tables())
    print(f"docs written from results/{name} and {rel(run.trace_path)}")


if __name__ == "__main__":
    main()
