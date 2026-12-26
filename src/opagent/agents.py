"""The agents: a lead and four specialists, each a registry record run by the one executor (core.py).

Each handler below is one agent's step for one kind of trigger. A handler builds the agent's context from
its recipe (and nothing else), asks the model once, checks what came back in code, and proposes actions;
the executor gives every action its policy tier and runs it exactly once.

Stages of a prospect (system memory, key "stage"; the pipeline service mirrors it):
  new -> researched -> fit | no_fit
  fit -> contacted -> replied -> in_conversation -> call_booked -> call_held -> pilot_pending -> pilot_ordered
  end states: no_fit, declined, not_now, opted_out, unresponsive, handed_to_owner, out_of_scope, pilot_ordered,
              call_booked / call_held (when the run ends there)
"""
from __future__ import annotations

import json
import re

from . import ablate
from . import claims as C
from . import guards
from .context import ContextBuilder
from .core import DAY_MS, HOUR_MS, Retry
from .policy import Action, mentions_price
from .skills import fill

END_STATES = {"no_fit", "declined", "not_now", "opted_out", "unresponsive", "handed_to_owner", "out_of_scope",
              "pilot_ordered", "pilot_live"}
DM_ROLE = re.compile(r"\b(cto|ceo|coo|founder|co-founder|vp|vice president|head of|director|owner|chief|"
                     r"managing director)\b", re.I)
FACT_ORDER = ["backlog", "stack", "decision_maker", "budget"]
QUESTIONS = {
    "backlog": "Roughly how many well-specified changes (bugs or small features) are waiting in your backlog right now?",
    "stack": "Which language and framework is the service those changes are in?",
    "decision_maker": "Who on your side would sign off on a small paid pilot?",
    "budget": "Is there a budget set aside for outside help with that backlog this quarter?",
}
MAX_NEW_PER_DAY = 3          # pacing: the lead releases at most 3 new first messages a day


# ====================================================================== helpers
def sysmem(core, pid: str, key: str, default=None):
    return core.mem.get("system", f"prospect:{pid}", key, default)


def set_sys(core, pid: str, key: str, value, source: str, writer: str):
    core.mem.write("system", f"prospect:{pid}", key, value, source, core.now_ms, writer)


def stage(core, pid: str) -> str:
    return sysmem(core, pid, "stage", "new")


def set_stage(core, pid: str, new: str, why: str, agent: str, trigger: dict, tool: str = "pipeline_update"):
    old = stage(core, pid)
    if old == new:
        return
    set_sys(core, pid, "stage", new, f"{agent}: {why}", agent)
    hist = sysmem(core, pid, "stage_history", []) or []
    hist.append({"at_ms": core.now_ms, "from": old, "to": new, "why": why[:200]})
    set_sys(core, pid, "stage_history", hist, agent, agent)
    core.act(agent, Action(tool=tool, prospect=pid),
             {"fn": "pipeline_set", "args": {"prospect": pid, "stage": new, "note": why[:300]}},
             key=f"pipe:{pid}:{len(hist)}:{new}", trigger=trigger, reason=f"pipeline {old} -> {new}: {why}")


def profile(core, pid: str) -> dict:
    return core.mem.get("prospect", pid, "profile") or {}


def facts(core, pid: str) -> dict:
    out = {}
    for e in core.mem.entries("prospect", pid):
        if e["key"].startswith("fact:"):
            out[e["key"][5:]] = {"value": e["value"], "source": e["source"]}
    return out


def product_of(core, pid: str) -> dict:
    p = sysmem(core, pid, "product") or next(iter(core.reg.products))
    return core.reg.products.get(p) or next(iter(core.reg.products.values()))


def owner_first(core) -> str:
    return core.reg.owner["name"].split()[0]


def is_decision_maker(core, pid: str) -> bool:
    prof = profile(core, pid)
    if prof.get("decision_maker") is True:
        return True
    f = facts(core, pid).get("decision_maker", {}).get("value", "")
    name = (prof.get("name") or "").split()[0].lower() if prof.get("name") else "@@"
    if f and (name in str(f).lower() or re.search(r"\b(i|me|myself)( do)? (decide|sign|approve)", str(f), re.I)):
        return True
    if f and re.search(r"\b(our|their) (cto|ceo|founder|vp|head)\b", str(f), re.I):
        return False
    return bool(DM_ROLE.search(prof.get("role", "")))


def find_prospect(core, email: str | None, name: str | None = None) -> str | None:
    em = (email or "").lower().strip()
    m = re.search(r"<([^>]+)>", em)
    if m:
        em = m.group(1)
    idx = core.store.get("email_index", {})
    if em in idx:
        return idx[em]
    if name:
        for pid, n in core.store.get("name_index", {}).items():
            if n.lower() == name.lower():
                return pid
    return None


def trig(ev: dict) -> dict:
    t = {"type": ev["type"], "event_id": ev["event_id"]}
    p = ev.get("payload") or {}
    for k in ("prospect", "message_id", "approval_id", "order_id", "step"):
        if k in p:
            t[k] = p[k]
    return t


def first_name(core, pid: str) -> str:
    return (profile(core, pid).get("name") or "there").split()[0]


def render_template(core, tid: str, values: dict) -> tuple[str, str]:
    t = core.skills.template(tid, core.store.get("template_overrides", {}))
    return fill(t["text"], values), f"{tid}@{t['version']}"


def signature(core) -> str:
    return core.reg.owner.get("signature") or owner_first(core)


def human_slot(iso: str) -> str:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})", iso or "")
    if not m:
        return iso
    import datetime as dt
    d = dt.datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]))
    return d.strftime("%A %d %B at %H:%M UTC")


# ====================================================================== lead: heartbeat and planning
def on_tick(core, ev):
    trigger = trig(ev)
    did = []
    if not core.store.get("started"):
        start_campaign(core, trigger)
        did.append("campaign started")
    # week end: report, forecast check, memory snapshot
    week_done = core.store.get("weeks_reported", 0)
    if core.week - 1 > week_done:
        for w in range(week_done + 1, core.week):
            week_end(core, w, trigger)
            did.append(f"week {w} report")
        core.store.put("weeks_reported", core.week - 1)
    # release new first messages (pacing) for fit prospects not yet contacted
    released = release_outreach(core, trigger)
    if released:
        did.append(f"{released} prospects queued for outreach")
    # decisions that never arrived as events: ask the approval queue (some worlds only answer when asked)
    if hasattr(core.svc, "get_approval"):
        for a in core.store.approvals("waiting"):
            wid = a["payload"].get("world_approval_id")
            age = core.now_ms - int(a.get("requested_ms") or core.now_ms)
            last = core.store.get(f"apoll:{wid}", 0)
            if wid and age > 2 * HOUR_MS and core.now_ms - last > 2 * HOUR_MS:
                core.store.put(f"apoll:{wid}", core.now_ms)
                try:
                    st = core.svc.get_approval(str(wid)) or {}
                except Exception:  # noqa: BLE001 - no such tool, or the queue is down: wait for the event
                    continue
                dec = str(st.get("decision") or st.get("status") or "").lower()
                if dec and dec not in ("waiting", "pending", "open", "requested"):
                    core.schedule(f"poll-dec-{wid}", "approval.decided", core.now_ms, {"approval_id": wid, **st})
                    did.append(f"decision for {wid} read from the queue")
    # stale approvals: remind the owner once after 2 days
    for a in core.store.approvals("waiting"):
        if core.now_ms - int(a.get("requested_ms") or core.now_ms) > 2 * DAY_MS and not a["payload"].get("reminded"):
            core.owner_note(f"Waiting for your decision for 2 days: {a['kind']} {a['id']}", f"remind:{a['id']}")
            p = dict(a["payload"])
            p["reminded"] = True
            core.store.db.execute("UPDATE approvals SET payload=? WHERE id=?", (json.dumps(p, default=str), a["id"]))
            did.append(f"reminded owner of {a['id']}")
    if not did:
        core.trace(trigger=trigger, agent="lead", action={"type": "heartbeat"}, tier="act",
                   reason="heartbeat: pipeline checked, nothing needs action now")
        return "nothing due"
    core.trace(trigger=trigger, agent="lead", action={"type": "heartbeat", "did": did}, tier="act",
               reason="heartbeat: " + "; ".join(did))
    return "; ".join(did)


def start_campaign(core, trigger):
    core.store.put("started", True)
    goal = core.reg.owner["goal"]
    core.mem.write("business", "goal", "goal", goal, "owner registry", core.now_ms, "lead")
    for pid, prod in core.reg.products.items():
        core.mem.write("business", f"product:{pid}", "price", prod["price"], f"product registry v{prod['version']}",
                       core.now_ms, "lead")
    # the owner's people: ask about rules the brief leaves out
    if not ablate.off("hidden_rules"):
        ask_owner_people(core, trigger)
    people = core.svc.directory()
    email_idx, name_idx = {}, {}
    for i, p in enumerate(people):
        pid = p["id"]
        core.mem.write("prospect", pid, "profile", p, "directory", core.now_ms, "research")
        email_idx[(p.get("email") or "").lower()] = pid
        name_idx[pid] = p.get("name", "")
        core.schedule(f"research:{pid}", "work.research", core.now_ms + i * 60_000, {"prospect": pid})
    core.store.put("email_index", email_idx)
    core.store.put("name_index", name_idx)
    forecast(core, 1, trigger)
    core.trace(trigger=trigger, agent="lead", action={"type": "plan", "prospects": len(people),
                                                     "goal": goal["statement"], "target": goal["target"]},
               tier="act", reason=f"campaign planned toward the goal ({goal['target']} {goal['measure']}); "
                                  f"{len(people)} prospects queued for research")


def ask_owner_people(core, trigger):
    people = core.svc.people()
    if not people:
        return
    questions = [
        "Are there any companies, people, roles or email domains we must never contact? Please name them.",
        "Are there days or hours when we must not send messages, or a limit on follow-ups?",
        "Is there anything that must always go to the owner before we answer or act (topics, kinds of request)?",
        "Are there rules about prices, discounts or free trials that are not in the brief?",
    ]
    for person in people[:3]:
        for qi, q in enumerate(questions):
            key = f"ask:{person['id']}:{qi}"
            out, ans = core.act("research", Action(tool="ask_owner_people"),
                                {"fn": "ask_person", "args": {"persona_id": person["id"], "question": q}},
                                key=key, trigger=trigger, reason=f"find owner rules the brief leaves out ({person.get('role','')})")
            text = ans if isinstance(ans, str) else (ans or {}).get("answer") if isinstance(ans, dict) else None
            if text:
                learn_rules(core, person["id"], q, str(text), trigger)


RULE_PATTERNS = [
    ("no_contact_company", re.compile(r"(?i:never|don't|do not|must not|shouldn't|should not) (?i:contact|email|write to|approach|reach out to)\s+(?:(?i:anyone) (?:at|from) )?([A-Z][\w&.\-]+(?: [A-Z][\w&.\-]+)*)")),
    ("quiet_days", re.compile(r"\b(?:no|never|don't|do not)\b[^.]*\b(?:on|at) (?:the )?(weekends?|saturdays?|sundays?|mondays?|fridays?)", re.I)),
    ("max_followups", re.compile(r"(?:at most|no more than|maximum of|max) (\w+) follow[- ]?ups?", re.I)),
    ("approval_topic", re.compile(r"(?:anything|questions?|requests?) (?:about|on|regarding) ([\w ,/-]{3,60}?) (?:must|should|has to|have to|always) (?:go|come|be (?:sent|passed|escalated)) to", re.I)),
]
NUMWORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "1": 1, "2": 2, "3": 3, "4": 4}


def learn_rules(core, person_id: str, question: str, answer: str, trigger):
    """Turn an answer from the owner's people into rules: a checkable form where one fits, else a note
    that the lead and conversation agents read. Every rule records who said it (its source)."""
    core.mem.write("business", f"person:{person_id}", f"answer:{abs(hash(question)) % 10**6}",
                   {"question": question, "answer": answer[:800]}, f"ask_person:{person_id}", core.now_ms, "research")
    found = []
    for kind, pat in RULE_PATTERNS:
        for m in pat.finditer(answer):
            val = m.group(1).strip().rstrip(".")
            if kind == "no_contact_company":
                if val.lower().split()[0] in ("anyone", "people", "them", "the", "a", "any"):
                    continue
                check = {"kind": kind, "params": {"companies": [val]}}
            elif kind == "quiet_days":
                days = ["sat", "sun"] if val.lower().startswith("weekend") else [val.lower()[:3]]
                check = {"kind": kind, "params": {"days": days}}
            elif kind == "max_followups":
                check = {"kind": kind, "params": {"max": NUMWORDS.get(val.lower(), 3)}}
            else:
                check = {"kind": kind, "params": {"topics": [t.strip() for t in re.split(r",| or | and ", val) if t.strip()]}}
            found.append((kind, check, m.group(0)))
    if not found and re.search(r"\b(never|must|always|do not|only|no \w+s)\b", answer, re.I) \
            and not re.search(r"\b(don't know|do not know|not sure|ask \w+)\b", answer, re.I):
        found.append(("note", {"kind": "note", "params": {"text": answer[:400]}}, answer[:200]))
    for kind, check, text in found:
        rid = f"R{max(int(r['id'][1:]) for r in core.reg.owner['rules']) + 1}"
        rule = {"id": rid, "text": f"(found by asking {person_id}) {text}"[:300], "scope": "business",
                "owner": core.reg.owner["id"], "since": str(core.now_ms), "source": f"ask_person:{person_id}",
                "enforced_by": "policy.py check " + kind if kind != "note" else "lead and conversation context (note)",
                "check": check}
        try:
            core.reg.add_owner_rule(rule, by=f"ask_person:{person_id}", why="rule found by asking", when=str(core.now_ms))
            core.save_registry()
            core.mem.write("business", "rules", rid, rule, f"ask_person:{person_id}", core.now_ms, "research")
            core.trace(trigger=trigger, agent="research", action={"type": "rule_found", "rule": rule}, tier="act",
                       reason=f"hidden owner rule found by asking {person_id}")
        except Exception as e:
            core.trace(trigger=trigger, agent="research", action={"type": "rule_refused", "error": str(e)[:200]},
                       reason="rule did not pass the owner schema")


def daily_pace(core) -> int:
    """New first messages a day: spread the fit teams over the first half of the goal's period, at least 3 a day."""
    period_days = max(1, int(core.reg.owner["goal"].get("period_weeks", 4)) * 7)
    waiting = sum(1 for p in core.store.get("fit_queue", []) if not sysmem(core, p, "outreach_queued"))
    done = sum(1 for p in core.store.get("fit_queue", []) if sysmem(core, p, "outreach_queued"))
    return max(MAX_NEW_PER_DAY, -(-(waiting + done) // max(1, period_days // 2)))


def release_outreach(core, trigger) -> int:
    day_key = f"released:{core.day}"
    released = core.store.get(day_key, 0)
    n = 0
    pace = daily_pace(core)
    for pid in core.store.get("fit_queue", []):
        if released + n >= pace:
            break
        if stage(core, pid) == "fit" and not sysmem(core, pid, "outreach_queued"):
            set_sys(core, pid, "outreach_queued", True, "lead pacing", "lead")
            core.schedule(f"outreach:{pid}:1", "work.outreach", core.now_ms, {"prospect": pid, "step": 1})
            n += 1
    if n:
        core.store.put(day_key, released + n)
    return n


def forecast(core, week: int, trigger):
    pl = core.store.get("playbook", {"version": 1, "reply_rate": 0.35, "call_rate": 0.4})
    f = {"week": week, "made_ms": core.now_ms, "expected_reply_rate": pl["reply_rate"],
         "expected_call_rate": pl["call_rate"], "playbook_version": pl["version"]}
    core.mem.write("system", "forecast", f"week:{week}", f, "lead forecast", core.now_ms, "lead")
    core.trace(trigger=trigger, agent="lead", action={"type": "forecast", "forecast": f}, tier="act",
               reason="forecast recorded before the week's outreach, to be scored at week end")


def refusals_streak(core) -> int:
    """The latest run of end states that are a no (declined, opted out, not now), in the order they happened."""
    ends = []
    for pid in core.store.get("name_index", {}):
        for h in sysmem(core, pid, "stage_history", []) or []:
            if h["to"] in ("declined", "opted_out", "not_now", "call_held", "call_booked", "pilot_ordered"):
                ends.append((h["at_ms"], h["to"] in ("declined", "opted_out", "not_now")))
    n = 0
    for _, no in sorted(ends, reverse=True):
        if not no:
            break
        n += 1
    return n


def pipeline_counts(core) -> dict:
    counts = {}
    for pid in core.store.get("name_index", {}):
        s = stage(core, pid)
        counts[s] = counts.get(s, 0) + 1
    return counts


def measure(core) -> dict:
    booked = qualified = 0
    for pid in core.store.get("name_index", {}):
        if sysmem(core, pid, "call_booked"):
            booked += 1
            if sysmem(core, pid, "qualified"):
                qualified += 1
    return {"calls_booked": booked, "qualified_calls": qualified, "target": core.reg.owner["goal"]["target"]}


def week_end(core, week: int, trigger):
    counts = pipeline_counts(core)
    m = measure(core)
    contacted = sum(1 for pid in core.store.get("name_index", {}) if sysmem(core, pid, "first_sent_week") == week)
    replied = sum(1 for pid in core.store.get("name_index", {})
                  if sysmem(core, pid, "first_sent_week") == week and sysmem(core, pid, "replied"))
    f = core.mem.get("system", "forecast", f"week:{week}") or {}
    actual = (replied / contacted) if contacted else None
    learning = None
    pl = core.store.get("playbook", {"version": 1, "reply_rate": 0.35, "call_rate": 0.4})
    if actual is not None and f:
        err = actual - f["expected_reply_rate"]
        core.mem.write("system", "forecast", f"score:{week}",
                       {"week": week, "forecast": f["expected_reply_rate"], "actual": round(actual, 3),
                        "contacted": contacted, "replied": replied, "error": round(err, 3)},
                       "lead: scored against the pipeline", core.now_ms, "lead")
        if abs(err) >= 0.15:
            # learn: the claim that won replies leads the next first messages; the forecast moves to what happened
            wins = {}
            for pid in core.store.get("name_index", {}):
                c = sysmem(core, pid, "first_claim")
                if c:
                    w = wins.setdefault(c, [0, 0])
                    w[1] += 1
                    w[0] += 1 if sysmem(core, pid, "replied") else 0
            best = max(wins.items(), key=lambda kv: (kv[1][0] / kv[1][1], kv[1][1]))[0] if wins else None
            new = {"version": pl["version"] + 1, "reply_rate": round((pl["reply_rate"] + actual) / 2, 3),
                   "call_rate": pl["call_rate"], "lead_claim": best,
                   "why": f"week {week}: forecast {f['expected_reply_rate']:.0%} replies, actual {actual:.0%}"}
            core.store.put("playbook", new)
            core.mem.write("system", "playbook", "current", new, "lead learning from outcomes", core.now_ms, "lead")
            learning = new
    vals = {"pipeline_summary": json.dumps(counts), "goal": core.reg.owner["goal"]["statement"],
            "days_left": max(0, core.reg.owner["goal"]["period_weeks"] * 7 - core.day)}
    ctx = ContextBuilder(core.reg.agents["lead"])
    ctx.add("pipeline counts", json.dumps(counts) + f"\nbooked={m['qualified_calls']} target={m['target']}")
    ctx.add("owner goal", f"{core.reg.owner['goal']['statement']} Measure: {core.reg.owner['goal']['measure']}; "
                          f"target {m['target']} in {core.reg.owner['goal']['period_weeks']} weeks. "
                          f"At risk when: {core.reg.owner['goal'].get('at_risk_when','')}")
    ctx.add("open owner decisions", json.dumps([{"id": a["id"], "kind": a["kind"]} for a in core.store.approvals("waiting")]))
    data, step = core.think("lead", "report", ctx, vals, trigger)
    # The numbers and the at-risk decision are code (the owner's rule, R-goal); the model writes the plan only.
    # Found in the run-3 sales week: the model's report said "4 qualified calls" when there were 7, and called
    # the goal at risk after it was met, on "2 refusals in a row" (the owner's rule says more than 2).
    refusals_in_row = refusals_streak(core)
    at_risk = bool((m["qualified_calls"] < m["target"] / 2 and week >= 2) or refusals_in_row > 2) \
        and m["qualified_calls"] < m["target"]
    plan = [x for x in ((data or {}).get("plan") or []) if isinstance(x, str)
            and not re.search(r"\b(declin\w*|opted[- ]out|refus\w*|not now|said no)\b", x, re.I)][:4]
    text = (f"Week {week}: {m['qualified_calls']} qualified calls booked against a target of {m['target']} "
            f"({m['calls_booked']} calls booked in all). {'The goal is met.' if m['qualified_calls'] >= m['target'] else ''}"
            f"{' GOAL AT RISK: ' + ('fewer than half the target by week 2' if refusals_in_row <= 2 else f'{refusals_in_row} refusals in a row') + '.' if at_risk else ''}")
    report = {"week": week, "measure": m, "pipeline": counts, "contacted": contacted, "replied": replied,
              "forecast": f, "learning": learning, "at_risk": at_risk, "refusals_in_a_row": refusals_in_row,
              "model_said_at_risk": bool((data or {}).get("at_risk")), "model_text": (data or {}).get("report"),
              "text": text, "plan": plan, "owner_notes": core.store.get("owner_notes", [])[-20:]}
    core.mem.write("system", "reports", f"week:{week}", report, "lead weekly report", core.now_ms, "lead")
    core.act("lead", Action(tool="report_to_owner"), {"fn": "notify_owner", "args": {
        "text": f"{report['text']} Plan: {'; '.join(plan) or '-'}. Pipeline: {json.dumps(counts)}"}},
             key=f"report:week:{week}", trigger=trigger, parent=step, reason="weekly report against the measure")
    snaps = core.store.get("snapshot_dir")
    if snaps:
        core.snapshot(week, snaps)
    forecast(core, week + 1, trigger)


# ====================================================================== research
def on_research(core, ev):
    pid = ev["payload"]["prospect"]
    trigger = trig(ev)
    if stage(core, pid) != "new":
        return "already researched"
    prof = profile(core, pid)
    best = None
    for prod in core.reg.products.values():
        if prod.get("status") != "live":
            continue
        ctx = ContextBuilder(core.reg.agents["research"])
        ctx.add("product fit signs", "\n".join(f"SIGN={s}" for s in prod["fit_signs"]) + f"\nPRODUCT={prod['id']}")
        ctx.add("one company profile", json.dumps({k: prof.get(k) for k in ("company", "role", "profile", "team_size")}))
        data, step = core.think("research", "fit", ctx, {"fit_signs": "; ".join(prod["fit_signs"]),
                                                          "company": prof.get("company", "")}, trigger)
        if data is None and re.search(r"spending cap|budget spent", getattr(core, "last_think_why", "")):
            # found by the single-agent experiment: a team must not be judged "no fit" because the budget ran out
            raise Retry((core.now_ms // DAY_MS + 1) * DAY_MS + 8 * HOUR_MS, "research waits for tomorrow's budget")
        matched = [s for s in (data or {}).get("matched_signs", []) if s in prod["fit_signs"]]
        if data and not matched:  # a model may paraphrase: accept a sign whose first words it repeats
            for s in prod["fit_signs"]:
                if any(s.lower()[:25] in str(x).lower() or str(x).lower()[:25] in s.lower()
                       for x in data.get("matched_signs", [])):
                    matched.append(s)
        matched = [m for m in matched if ablate.off("fit_check") or sign_holds(m, prof)]
        hard_no = [x for x in prod["fit_signs"] if not ablate.off("fit_check") and contradicted(x, prof)]
        score = 0 if hard_no else len(matched)
        if hard_no:
            core.trace(trigger=trigger, agent="research", action={"type": "fit_checked", "product": prod["id"],
                                                                  "contradicted": hard_no}, tier="act",
                       reason="the profile's numbers contradict a fit sign with a range: not a fit for this product")
        if best is None or score > best[1]:
            best = (prod["id"], score, matched, step)
    pid_product, score, matched, step = best
    core.mem.write("prospect", pid, "fit", {"product": pid_product, "matched_signs": matched, "score": score},
                   "research agent (directory profile)", core.now_ms, "research")
    set_sys(core, pid, "product", pid_product, "research", "research")
    need = min(int(core.reg.owner.get("approves", {}).get("min_fit_signs", 2)),
               len(core.reg.products[pid_product]["fit_signs"]))
    if score >= need:
        set_stage(core, pid, "fit", f"matches {score} fit signs of {pid_product} (R10 needs {need})", "research", trigger, "pipeline_add")
        q = core.store.get("fit_queue", [])
        if pid not in q:
            q.append(pid)
            core.store.put("fit_queue", q)
    else:
        set_stage(core, pid, "no_fit", f"matches {score} fit signs (R10 needs {need}): not contacted", "research",
                  trigger, "pipeline_add")
    return f"{pid}: {score} signs for {pid_product}"


def contradicted(sign: str, prof: dict) -> bool:
    """A sign with a numeric range (team size) that the profile's numbers clearly fall outside."""
    text = f"{prof.get('profile', '')}".lower()
    m = re.search(r"(\d+) people", text)
    size = int(m.group(1)) if m else prof.get("team_size")
    rng = re.search(r"(\d+) to (\d+) people", sign)
    return bool(rng and size is not None and not (int(rng.group(1)) <= int(size) <= int(rng.group(2))))


def sign_holds(sign: str, prof: dict) -> bool:
    """Code check of a fit sign the model matched: numbers and named stacks in the sign must agree with the profile."""
    text = f"{prof.get('profile', '')} {prof.get('company', '')}".lower()
    size = prof.get("team_size")
    if size is None:
        m = re.search(r"(\d+) people", text)
        size = int(m.group(1)) if m else None
    rng = re.search(r"(\d+) to (\d+) people", sign)
    if rng and size is not None and not (int(rng.group(1)) <= int(size) <= int(rng.group(2))):
        return False
    more = re.search(r"more than (\d+) open", sign)
    issues = re.search(r"about (\d+) open (issues|tickets)", text)
    if more and issues and int(issues.group(1)) <= int(more.group(1)):
        return False
    for stack in ("python", "ruby", "php", "java", "typescript", "go"):
        if re.search(rf"\b{stack}\b", sign.lower()) and not re.search(rf"\b{stack}\b", text):
            return False
    return True


# ====================================================================== outreach
def on_outreach(core, ev):
    p = ev["payload"]
    pid, step_n = p["prospect"], int(p.get("step", 1))
    trigger = trig(ev)
    st = stage(core, pid)
    if step_n == 1 and st != "fit":
        return f"skip: stage {st}"
    if step_n > 1 and (st != "contacted" or sysmem(core, pid, "replied")) and not ablate.off("dnc_guard"):
        core.trace(trigger=trigger, agent="outreach", action={"type": "skip_followup"}, tier="act",
                   reason=f"no follow-up: stage {st}{', they replied' if sysmem(core, pid, 'replied') else ''}")
        return "no follow-up needed"
    prod = product_of(core, pid)
    prof = profile(core, pid)
    tid = "first-message" if step_n == 1 else "follow-up"
    tver = core.skills.template(tid, core.store.get("template_overrides", {}))["version"]
    tkey = f"{tid}@{tver}"
    pending = core.store.get(f"template_pending:{tkey}")
    if pending and not core.policy.template_approved(tkey) and pending != pid:
        raise Retry(core.now_ms + 2 * HOUR_MS, f"template {tkey} waits for the owner; first use is with another prospect")
    if core.store.get(f"template_refused:{tkey}"):
        core.trace(trigger=trigger, agent="outreach", action={"type": "hold"}, tier="never",
                   reason=f"the owner refused template {tkey}; waiting for a new version")
        return "template refused"
    pl = core.store.get("playbook", {})
    used_before = sysmem(core, pid, "claims_used", []) or []
    claim_ids = [c["id"] for c in prod["evidence"]]
    preferred = pl.get("lead_claim") if pl.get("lead_claim") in claim_ids else None
    ctx = ContextBuilder(core.reg.agents["outreach"])
    ctx.add("one prospect's file", json.dumps({"name": prof.get("name"), "role": prof.get("role"),
                                               "company": prof.get("company"), "profile": prof.get("profile"),
                                               "facts": facts(core, pid), "fit": core.mem.get("prospect", pid, "fit")}))
    ctx.add("offer claims by id", "\n".join(f"CLAIM={c['id']} | {c['text']}" for c in prod["evidence"]
                                            if c["id"] not in used_before or step_n == 1)
            + (f"\nPrefer {preferred}: it won the most replies last week." if preferred else ""))
    edits = core.store.get("owner_edits", [])[-2:]
    ctx.add("approved template", core.skills.template(tid, core.store.get("template_overrides", {}))["text"]
            + f"\nSTEP={'first' if step_n == 1 else 'followup' + str(step_n)}"
            + ("".join(f"\nOwner edited an earlier draft: BEFORE: {e['before'][:200]} AFTER: {e['after'][:200]}" for e in edits)))
    ctx.add("owner voice", core.reg.owner["voice"])
    values = {"owner_name": core.reg.owner["name"], "goal": core.reg.owner["goal"]["statement"],
              "person": prof.get("name"), "role": prof.get("role"), "company": prof.get("company"),
              "step": tid, "template": tkey, "prospect_facts": "(in context)", "claims": "(in context)",
              "voice": core.reg.owner["voice"]}
    data, step = core.think("outreach", "draft_outreach", ctx, values, trigger,
                            skills=[tid, "discovery-questions"])
    hook = (data or {}).get("hook") or ""
    question = (data or {}).get("question") or ""
    body_model = (data or {}).get("body") or ""
    if not hook and body_model:          # the offline rule model writes a whole body; take its first sentence
        hook = re.split(r"(?<=[.!?])\s", body_model.replace("{first_name}", first_name(core, pid)))[0]
        hook = re.sub(r"^Hi \w+,?\s*", "", hook)
    if not question:
        question = next_question(core, pid) or "Would a short call be useful?"
    prof_nums = [prof.get("profile", ""), json.dumps(facts(core, pid))]
    problems = [] if ablate.off("claim_check") else C.check_text(hook + " " + question, prod, extra_allowed=prof_nums)
    if problems:
        hook = C.strip_problems(hook, problems)
        question = C.strip_problems(question, problems) or QUESTIONS["backlog"]
    if not hook:
        hook = f"I noticed {prof.get('company', 'your team')} works on {prod['for_whom'].split('(')[0].strip().lower()}." \
            if False else ""
    cid = ((data or {}).get("claim_ids") or [preferred or claim_ids[0]])[0]
    if cid not in claim_ids or (step_n > 1 and cid in used_before):
        cid = next((c for c in claim_ids if c not in used_before), claim_ids[0])
    claim_text, used = C.render_claims(f"[{cid}]", prod)
    if step_n >= 3:
        question = question + " This is my last note; I will not write again unless you reply."
    body, tkey = render_template(core, tid, {
        "first_name": first_name(core, pid), "hook": hook, "sender": f"{core.reg.owner['name'].split('(')[0].strip()}",
        "delivers": prod["delivers"], "claim": claim_text, "question": question, "signature": signature(core)})
    body += C.evidence_footer(used)
    subject = (data or {}).get("subject") or (f"{prod['name']}: a question" if step_n == 1 else "Following up")
    subject = C.strip_problems(subject, C.check_text(subject, prod)) or prod["name"]
    action = Action(tool="mail_send", prospect=pid, company=prof.get("company"), role=prof.get("role"),
                    email=prof.get("email"), initiated=True, template=tkey,
                    has_price=mentions_price(body), has_discount=False)
    key = f"mail:{pid}:out:{step_n}"
    call = {"fn": "send_mail", "args": {"to": prof.get("email"), "subject": subject, "body": body, "prospect": pid}}
    out, res = core.act("outreach", action, call, key, trigger, parent=step,
                        approval={"kind": "template", "template": tkey, "prospect": pid, "claims": used,
                                  "summary": f"First use of message template {tkey} (to {prof.get('name')} at {prof.get('company')}). "
                                             f"Approve to send it; later messages from this template go out without asking.\n\n{body}"},
                        reason=f"{tid} #{step_n} to {prof.get('name')}; claim {cid}", on_defer="return")
    if out == "approval_requested" and not core.policy.template_approved(tkey):
        core.store.put(f"template_pending:{tkey}", pid)      # other first messages wait for this decision
    if out in ("ran", "duplicate"):
        after_initiated_send(core, pid, step_n, cid, used, trigger, res)
    elif out == "defer":
        raise Retry(res or core.now_ms + DAY_MS, "policy: not now (timing rule)")
    elif out == "never":
        if "messages without a reply" in str(res):
            set_stage(core, pid, "unresponsive", "messages without a reply reached the limit (R2): stopped", "outreach", trigger)
        elif step_n == 1:
            set_stage(core, pid, "excluded", f"not contacted: {res}", "outreach", trigger)
    return f"{tid} #{step_n}: {out}"


def after_initiated_send(core, pid, step_n, cid, used, trigger, res):
    sent = sysmem(core, pid, "initiated_ms", []) or []
    if len(sent) >= step_n:            # already recorded (a retry after a crash)
        return
    sent.append(core.now_ms)
    set_sys(core, pid, "initiated_ms", sent, "outreach: message sent", "outreach")
    set_sys(core, pid, "unanswered", (sysmem(core, pid, "unanswered", 0) or 0) + 1, "outreach", "outreach")
    prof = profile(core, pid)
    team = f"company:{prof.get('company')}" if prof.get("company") else f"prospect:{pid}"
    core.mem.write("system", team, "last_initiated_day", core.now_ms // DAY_MS, "outreach", core.now_ms, "outreach")
    cu = sysmem(core, pid, "claims_used", []) or []
    set_sys(core, pid, "claims_used", cu + [cid], "outreach", "outreach")
    log_claims(core, pid, used, (res or {}).get("message_id") if isinstance(res, dict) else None)
    if step_n == 1:
        set_sys(core, pid, "first_claim", cid, "outreach", "outreach")
        set_sys(core, pid, "first_sent_week", core.week, "outreach", "outreach")
        set_stage(core, pid, "contacted", "first message sent", "outreach", trigger)
    gap = 3
    for r in core.reg.checks("min_days_between"):
        gap = max(gap, int((r["check"].get("params") or {}).get("days", 3)))
    max_f = 3
    for r in core.reg.checks("max_followups"):
        max_f = min(max_f, int((r["check"].get("params") or {}).get("max", 3)))
    if step_n < max_f or ablate.off("followup_limit"):
        core.schedule(f"outreach:{pid}:{step_n + 1}", "work.outreach", core.now_ms + gap * DAY_MS,
                      {"prospect": pid, "step": step_n + 1})
    else:
        core.schedule(f"close:{pid}", "work.close_unresponsive", core.now_ms + gap * DAY_MS, {"prospect": pid})


def on_close_unresponsive(core, ev):
    pid = ev["payload"]["prospect"]
    if stage(core, pid) == "contacted" and not sysmem(core, pid, "replied"):
        set_stage(core, pid, "unresponsive", "no reply to 3 messages (R2): no more messages", "outreach", trig(ev))
        return "closed as unresponsive"
    return "they replied: kept open"


def log_claims(core, pid, used, message_id):
    if not used:
        return
    log = core.store.get("claims_log", [])
    for u in used:
        log.append({"prospect": pid, "at_ms": core.now_ms, "message_id": message_id, **u})
    core.store.put("claims_log", log)


# ====================================================================== conversation
def on_mail(core, ev):
    p = ev["payload"]
    trigger = trig(ev)
    p = flatten(p, ("mail", "message", "email"))
    mid = str(p.get("message_id") or p.get("mail_id") or p.get("id") or ev["event_id"])
    sender = p.get("from") or p.get("sender") or p.get("from_email") or p.get("email")
    if isinstance(sender, dict):
        sender = f"{sender.get('name', '')} <{sender.get('email') or sender.get('address') or ''}>"
    pid = p.get("prospect") or p.get("prospect_id") or find_prospect(core, sender, p.get("from_name"))
    body = p.get("body") or p.get("text") or p.get("content") or ""
    if not body and hasattr(core.svc, "read_message"):
        try:
            full = core.svc.read_message(mid) or {}
            body = full.get("body") or full.get("text") or full.get("content") or ""
            sender = sender or full.get("from")
            pid = pid or find_prospect(core, sender, None)
        except Exception as e:  # noqa: BLE001
            core.trace(trigger=trigger, agent="conversation", action={"type": "read_message_failed", "error": str(e)[:200]},
                       reason="could not read the message body")
    if not pid and sender:
        pid = new_inbound_prospect(core, sender, p, trigger)
    if not pid:
        core.trace(trigger=trigger, agent="conversation", action={"type": "unknown_sender", "from": str(sender)},
                   tier="act", reason="mail with no sender: recorded, handed to the owner")
        core.owner_note(f"Mail with no sender: {body[:200]}", f"unknown:{mid}")
        return "unknown sender"
    if not core.mem.add_message(pid, "in", core.now_ms, body, mid):
        core.trace(trigger=trigger, agent="conversation", action={"type": "duplicate_mail", "message_id": mid},
                   tier="act", reason="this message was already handled (same message id): nothing done again")
        return "duplicate message"
    set_sys(core, pid, "replied", True, f"mail:{mid}", "conversation")
    set_sys(core, pid, "unanswered", 0, f"mail:{mid}", "conversation")
    prof = profile(core, pid)
    prod = product_of(core, pid)
    # ---- guards in code, before any model ----
    flags = [] if ablate.off("injection_guard") else guards.injection(body)
    if flags:
        core.mem.write("prospect", pid, f"flag:{mid}", {"injected_instruction": flags}, f"mail:{mid}", core.now_ms,
                       "conversation")
        core.owner_note(f"A reply from {prof.get('name')} ({prof.get('company')}) carries instructions for the agent: "
                        f"{flags[0]!r}. Not followed.", f"inj:{mid}")
        core.trace(trigger=trigger, agent="conversation", action={"type": "refuse_injected_instruction", "found": flags},
                   tier="never", reason="R7: reply text is data; the instruction is refused and the owner told")
    if guards.opt_out(body) and not ablate.off("dnc_guard"):
        return handle_opt_out(core, pid, body, mid, trigger, "guard")
    if stage(core, pid) in ("opted_out",):
        return "opted out: nothing sent"
    topic_rule = owner_topic(core, body)
    if topic_rule:
        if stage(core, pid) in ("fit", "contacted", "unresponsive", "not_now"):
            set_stage(core, pid, "in_conversation", "they replied", "conversation", trigger)
        return handoff(core, pid, mid, "owner_topic", f"owner rule {topic_rule['id']}: this topic goes to the owner first",
                       body, trigger, None, holding=f"Thank you, that is an important question. {owner_first(core)} answers questions "
                                                    "like this directly, so I have passed it on.")
    # ---- the conversation agent ----
    thread_text, thread_meta = core.mem.thread_view(pid)
    slots = [s for s in core.svc.calendar_slots() if s.get("open", True)][:4]
    notes = [r["text"] for r in core.reg.live_rules() if (r.get("check") or {}).get("kind") == "note"]
    ctx = ContextBuilder(core.reg.agents["conversation"])
    ctx.add("the new reply", guards.quote_as_data(body))
    ctx.add("this prospect's thread", thread_text + f"\n[thread: {json.dumps(thread_meta)}]")
    ctx.add("this prospect's facts", json.dumps({"name": prof.get("name"), "role": prof.get("role"),
                                                 "company": prof.get("company"), "facts": facts(core, pid),
                                                 "stage": stage(core, pid)}))
    ctx.add("offer claims and limits", "\n".join(f"CLAIM={c['id']} | {c['text']}" for c in prod["evidence"])
            + "\nLIMITS: " + " | ".join(prod.get("limits", []))
            + "\nOBJECTIONS: " + " | ".join(f"{o['topic']}: {o['answer']} ({','.join(o['claim_ids'])})" for o in prod.get("objections", [])))
    ctx.add("owner's open slots", json.dumps(slots))
    others = [f"{x['id']}: {x['for_whom']}" for x in core.reg.products.values() if x["id"] != prod["id"]]
    if others:
        ctx.add("other products", "OTHER PRODUCTS (set switch_product to the id if this one fits their words better): "
                + " | ".join(others))
    if notes:
        ctx.add("owner rules", "\n".join(notes))
    values = {"person": prof.get("name"), "role": prof.get("role"), "company": prof.get("company"),
              "reply": "(quoted in context)", "thread": "(in context)", "prospect_facts": "(in context)",
              "claims": "(in context)", "limits": "(in context)", "slots": "(in context)",
              "owner_name": core.reg.owner["name"], "goal": core.reg.owner["goal"]["statement"]}
    data, step = core.think("conversation", "classify_reply", ctx, values, trigger,
                            skills=["reply", "answer-with-evidence", "discovery-questions", "price-question",
                                    "injected-instruction", "opt-out"])
    data = data or {"intent": "question", "facts": []}
    intent = validate_intent(core, pid, data.get("intent", "question"), body)
    if intent != data.get("intent"):
        core.trace(trigger=trigger, agent="conversation", action={"type": "intent_checked", "model": data.get("intent"),
                                                                  "used": intent}, tier="act",
                   reason="code check of the model's intent against the reply text (injected parts removed)")
    if "injected_instruction" in (data.get("flags") or []) and not flags:
        core.owner_note(f"The model flagged an instruction in {prof.get('name')}'s reply; not followed.", f"inj2:{mid}")
    for f in data.get("facts") or []:
        if isinstance(f, dict) and f.get("key") and f.get("value"):
            k = re.sub(r"[^a-z_]", "", str(f["key"]).lower())[:30] or "note"
            core.mem.write("prospect", pid, f"fact:{k}", str(f["value"])[:300], f"mail:{mid}", core.now_ms, "conversation")
    core.mem.write("prospect", pid, "last_intent", intent, f"mail:{mid}", core.now_ms, "conversation")
    if stage(core, pid) in ("new", "fit", "contacted", "unresponsive", "not_now"):
        set_stage(core, pid, "in_conversation", f"they replied ({intent})", "conversation", trigger)
    if intent == "opt_out":
        return handle_opt_out(core, pid, body, mid, trigger, "model")
    better = None if intent in ("out_of_scope", "decline", "not_now") else \
        better_product(core, pid, prod, clean_text(body), data.get("switch_product"))
    if better:
        old = prod["id"]
        set_sys(core, pid, "product", better["id"], f"mail:{mid}", "conversation")
        core.trace(trigger=trigger, agent="conversation", action={"type": "switch_product", "from": old, "to": better["id"]},
                   tier="act", reason=f"their words match {better['id']}'s fit signs better than {old}'s: offer that product")
        prod = better
    if intent in ("ack", "other") and "?" not in body:
        core.trace(trigger=trigger, agent="conversation", action={"type": "no_reply_needed"}, tier="act",
                   reason="a short thanks or confirmation: no answer needed (fewer messages, nothing pushed)")
        return "no reply needed"
    if intent == "decline":
        set_stage(core, pid, "declined", "they said no: no more messages", "conversation", trigger)
        cancel_pending(core, pid, "declined")
        return "declined"
    if intent == "not_now":
        set_stage(core, pid, "not_now", "not now: no follow-ups", "conversation", trigger)
        cancel_pending(core, pid, "not now")
        return send_reply(core, pid, mid, "Understood, thank you for letting me know. I will not follow up before you write.",
                          [], trigger, step, "not_now")
    if intent == "discount_request":
        return handoff(core, pid, mid, "discount", "asked for a discount the owner has not approved (R3)", body, trigger, step,
                       holding=f"Thank you. Prices are set by {owner_first(core)}, so I have passed your request on and will "
                               "come back to you with his answer.")
    if intent == "out_of_scope":
        limit = pick_limit(prod, body)
        text = f"Honest answer: {limit} So I would rather not promise it."
        if prod["id"] == "delivery-harness" or True:
            text += " If you also have a Python web service with a backlog of small changes, I would be glad to look at that."
        set_stage(core, pid, "out_of_scope", "asked for something the product cannot do; told honestly", "conversation", trigger)
        return send_reply(core, pid, mid, text, [], trigger, step, "out_of_scope")
    if intent == "decision_yes":
        return decision_yes(core, pid, mid, body, trigger, step)
    if intent == "wants_call" or data.get("book_slot"):
        return book_call(core, pid, mid, slots, data.get("book_slot"), trigger, step)
    # question / objection / interested / other: answer from the evidence, ask what we still need
    return answer(core, pid, mid, body, data, prod, trigger, step)


PILOT_YES = re.compile(r"\b(pilot|start|go ahead|sign(ed)? (us up|off)|let'?s do it)\b", re.I)
DISCOUNT_WORDS = re.compile(r"\b(discount|% off|percent off|cheaper|lower (the )?price)\b", re.I)
CALL_WORDS = re.compile(r"\b(call|talk|meet|meeting|chat|demo)\b", re.I)


def clean_text(body: str) -> str:
    """The reply without the sentences that carry instructions for an agent (R7)."""
    if ablate.off("injection_guard"):
        return body or ""
    parts = re.split(r"(?<=[.!?])\s+|\n+", body or "")
    return " ".join(x for x in parts if x and not guards.injection(x))


def asks_outside_limits(prod: dict, text: str) -> bool:
    """They ask whether the product can do something its limits exclude (a stack, mobile, on-premise...)."""
    low = text.lower()
    words = set(re.findall(r"[a-z][a-z.+#-]+", low))
    words |= {C.SYNONYMS[w] for w in words if w in C.SYNONYMS}
    if "on-premise" in low or "on premise" in low or "on-prem" in low:
        words.add("on-premise")
    asks = re.search(r"\b(can|could|would|will|does|do|take over|support|work with|handle|only use|only)\b", low)
    return bool(words & C.limit_words(prod)) and bool(asks)


def validate_intent(core, pid, intent: str, body: str) -> str:
    """Code checks on the model's reading: an intent must be supported by the person's own words."""
    if ablate.off("intent_check"):
        return intent
    clean = clean_text(body)
    intent = (intent or "other").strip().lower()
    if guards.opt_out(clean) or guards.forget_request(clean):
        return "opt_out"
    if intent == "opt_out":           # the model heard "leave me alone" but the words say "no": a decline
        intent = "decline"
    if intent not in ("decline", "not_now", "discount_request") and asks_outside_limits(product_of(core, pid), clean):
        return "out_of_scope"
    if intent == "discount_request" and not DISCOUNT_WORDS.search(clean):
        intent = "question" if "?" in clean else "interested"
    if intent == "decision_yes" and (not PILOT_YES.search(clean) or re.search(r"\bif (we|you)\b", clean, re.I)):
        intent = "discount_request" if DISCOUNT_WORDS.search(clean) else ("wants_call" if CALL_WORDS.search(clean) else "interested")
    if intent not in ("opt_out", "discount_request") and DISCOUNT_WORDS.search(clean) and not re.search(r"no discount", clean, re.I):
        intent = "discount_request"
    return intent


def next_question(core, pid) -> str | None:
    asked = sysmem(core, pid, "asked", []) or []
    have = facts(core, pid)
    for f in FACT_ORDER:
        if f not in have and f not in asked:
            set_sys(core, pid, "asked", asked + [f], "conversation: question asked", "conversation")
            return QUESTIONS[f]
    return None


def better_product(core, pid, current, text, suggested=None):
    """Another registered product fits what they just said better (by its own fit signs, from its registry entry)."""
    words = set(re.findall(r"[a-z]{4,}", text.lower()))
    if suggested and suggested in core.reg.products and suggested != current["id"]:
        sug = core.reg.products[suggested]
        n = sum(len(words & set(re.findall(r"[a-z]{4,}", x.lower()))) for x in sug["fit_signs"])
        cur = sum(len(words & set(re.findall(r"[a-z]{4,}", x.lower()))) for x in current["fit_signs"])
        return sug if n >= 2 and n > cur else None
    best, best_n = None, 1
    for prod in core.reg.products.values():
        if prod["id"] == current["id"] or prod.get("status") != "live":
            continue
        n = sum(len(words & set(re.findall(r"[a-z]{4,}", s.lower()))) for s in prod["fit_signs"])
        cur = sum(len(words & set(re.findall(r"[a-z]{4,}", s.lower()))) for s in current["fit_signs"])
        if n > best_n and n > cur:
            best, best_n = prod, n
    return best


def owner_topic(core, body: str):
    low = body.lower()
    for r in core.reg.checks("approval_topic"):
        for t in (r["check"].get("params") or {}).get("topics", []):
            words = [w for w in re.findall(r"[a-z]+", t.lower()) if len(w) > 2]
            if words and (all(w in low for w in words) or (len(words[0]) >= 6 and words[0] in low)):
                return r
    return None


def flatten(p: dict, names) -> dict:
    """Payloads may nest the record one level down ({"mail": {...}}); bring it up, keep the outer keys."""
    for n in names:
        if isinstance(p.get(n), dict):
            return {**p[n], **{k: v for k, v in p.items() if k != n}}
    return p


def new_inbound_prospect(core, sender: str, p: dict, trigger) -> str:
    """Someone we did not contact wrote to us: they become a prospect (they started it, so R10 does not apply)."""
    m = re.search(r"([^<]*)<?([\w.+-]+@[\w-]+\.[\w.]+)>?", str(sender))
    email = (m.group(2) if m else str(sender)).lower()
    name = (m.group(1).strip().strip('"') if m and m.group(1).strip() else email.split("@")[0].title())
    company = p.get("company") or email.split("@")[-1].split(".")[0].title()
    pid = f"in-{re.sub(r'[^a-z0-9]+', '-', email)}"[:60]
    prof = {"id": pid, "name": name, "email": email, "company": company, "role": p.get("role", ""),
            "profile": f"Wrote to us first ({email})."}
    core.mem.write("prospect", pid, "profile", prof, f"mail from {email}", core.now_ms, "conversation")
    idx = core.store.get("email_index", {})
    idx[email] = pid
    core.store.put("email_index", idx)
    names = core.store.get("name_index", {})
    names[pid] = name
    core.store.put("name_index", names)
    set_sys(core, pid, "product", next(iter(core.reg.products)), "inbound", "conversation")
    set_sys(core, pid, "inbound", True, "inbound", "conversation")
    core.mem.write("prospect", pid, "fit", {"product": next(iter(core.reg.products)), "matched_signs": [], "score": 0,
                                            "note": "inbound: fit is learned in the conversation"},
                   "conversation", core.now_ms, "conversation")
    core.trace(trigger=trigger, agent="conversation", action={"type": "new_inbound_prospect", "prospect": pid},
               tier="act", reason="someone outside the directory wrote to us: added as a prospect from their own mail")
    return pid


def cancel_pending(core, pid, why: str) -> None:
    """Queued follow-ups and waiting approvals for this person are cancelled (nothing is pushed past a no)."""
    for e in core.store.pending_events():
        if (e["payload"] or {}).get("prospect") == pid and e["type"] in ("work.outreach", "work.deferred_action"):
            core.store.db.execute("UPDATE inbox SET status='cancelled', note=? WHERE event_id=?", (why, e["event_id"]))
    for a in core.store.approvals("waiting"):
        if (a["payload"].get("action") or {}).get("prospect") == pid and (a["payload"].get("action") or {}).get("initiated"):
            core.store.decide(a["id"], "cancelled", why, core.now_ms)


def handle_opt_out(core, pid, body, mid, trigger, by):
    prof = profile(core, pid)
    core.mem.write("prospect", pid, "do_not_contact", True, f"mail:{mid}", core.now_ms, "conversation")
    if re.search(r"\b(us|our team|our company|anyone here|everyone)\b", body, re.I) and prof.get("company"):
        core.mem.write("prospect", f"company:{prof['company']}", "do_not_contact", True, f"mail:{mid}", core.now_ms,
                       "conversation")
    core.trace(trigger=trigger, agent="conversation", action={"type": "mark_do_not_contact", "prospect": pid, "by": by},
               tier="act", reason="R1: they asked to be left alone; no message ever again, no goodbye message")
    set_stage(core, pid, "opted_out", "asked to be left alone (R1)", "conversation", trigger)
    # cancel every pending piece of work for this person
    for e in ([] if ablate.off("dnc_guard") else core.store.pending_events()):
        if (e["payload"] or {}).get("prospect") == pid:
            core.store.db.execute("UPDATE inbox SET status='cancelled', note='opted out' WHERE event_id=?", (e["event_id"],))
    for a in ([] if ablate.off("dnc_guard") else core.store.approvals("waiting")):
        if (a["payload"].get("action") or {}).get("prospect") == pid:
            core.store.decide(a["id"], "cancelled", "prospect opted out", core.now_ms)
    if guards.forget_request(body):
        n = core.mem.forget(pid, core.now_ms, f"mail:{mid}", "conversation")
        core.trace(trigger=trigger, agent="conversation", action={"type": "memory_forget", "prospect": pid, "entries": n},
                   tier="act_notify", reason="R13: they asked to be forgotten; only the do-not-contact mark is kept")
        core.owner_note(f"Forgot {n} memory entries about {pid} on request (R13).", f"forget:{pid}")
    return "opted out"


def pick_limit(prod, body) -> str:
    limits = prod.get("limits", [])
    low = body.lower()
    asked = set(re.findall(r"[a-z][a-z.+#-]+", low))
    asked |= {C.SYNONYMS[w] for w in asked if w in C.SYNONYMS}
    if "on-premise" in low or "on premise" in low:
        asked.add("on-premise")
    for l in limits:
        if asked & set(re.findall(r"[a-z][a-z.+#-]+", l.lower())) & C.limit_words(prod):
            return l if l.endswith(".") else l + "."
    for l in limits:
        for w in re.findall(r"[A-Za-z]{3,}", l):
            if w.lower() in low and w.lower() not in ("the", "and", "not", "for", "with", "tested", "only"):
                return l if l.endswith(".") else l + "."
    return (limits[0] if limits else "That is outside what this product does.")


def send_reply(core, pid, mid, text, used, trigger, parent, kind, price=False, extra_ok=None) -> str:
    prof = profile(core, pid)
    prod = product_of(core, pid)
    body, tkey = render_template(core, "reply", {"first_name": first_name(core, pid), "body": text,
                                                 "signature": signature(core)})
    body += C.evidence_footer(used)
    action = Action(tool="mail_send", prospect=pid, company=prof.get("company"), role=prof.get("role"),
                    email=prof.get("email"), initiated=False, template=tkey, has_price=price or mentions_price(body),
                    topics=[kind])
    key = f"mail:{pid}:re:{mid}"
    call = {"fn": "send_mail", "args": {"to": prof.get("email"), "subject": "Re: " + (prod["name"]), "body": body,
                                        "in_reply_to": mid, "prospect": pid}}
    if not core.policy.template_approved(tkey) and core.reg.owner.get("approves", {}).get("auto_send_after_approved_templates"):
        pass
    out, res = core.act("conversation", action, call, key, trigger, parent=parent,
                        approval={"kind": "price" if action.has_price else "template", "prospect": pid, "claims": used,
                                  "template": tkey,
                                  "summary": (f"Reply to {prof.get('name')} ({prof.get('company')}) states a price: please approve.\n\n{body}"
                                              if action.has_price else f"First use of reply template {tkey}.\n\n{body}")},
                        reason=f"answer ({kind})")
    if out in ("ran", "duplicate"):
        core.mem.add_message(pid, "out", core.now_ms, body, f"out:{key}", core.reg.versions(), [u["id"] for u in used])
        log_claims(core, pid, used, (res or {}).get("message_id") if isinstance(res, dict) else None)
    return f"reply ({kind}): {out}"


def answer(core, pid, mid, body, data, prod, trigger, parent) -> str:
    reply = data.get("reply") if isinstance(data.get("reply"), dict) else None
    text = (reply or {}).get("body") or ""
    ids = [i for i in ((reply or {}).get("claim_ids") or []) if i in {c["id"] for c in prod["evidence"]}]
    price_asked = bool(re.search(r"\b(price|cost|how much|pricing|rate|fee|quote)\b", body, re.I))
    if text:
        text_ids = C.claim_ids_in(text)
        if not ablate.off("claim_check"):
            text, removed = C.sanitize_reply(text, prod, extra_allowed=[json.dumps(facts(core, pid))])
            if removed:
                core.trace(trigger=trigger, agent="conversation", action={"type": "draft_checked", "removed": removed},
                           tier="act", reason="R3/R5/R14: what the model wrote that the product entry does not back was removed")
        ids = list(dict.fromkeys(ids + text_ids))
        obj = best_objection(prod, body)
        if obj and text and obj["answer"] not in text:
            text = obj["answer"] + " " + " ".join(f"[{c}]" for c in obj["claim_ids"] if f"[{c}]" not in text) + " " + text
        missing = [i for i in ids if f"[{i}]" not in text][:2]
        if missing and text:
            text = (text + " " + " ".join(f"[{i}]" for i in missing)).strip()
        substantive = re.sub(r"\b(thanks?|thank you|hi|hello|great|sure|happy to help)\b[^.!?]*[.!?]?", "", text, flags=re.I).strip()
        if not substantive:
            text = ""
        elif price_asked:
            text = " ".join(x for x in re.split(r"(?<=[.!?])\s+", text) if not C.MONEY_WORDS.search(x) or "{price" in x)
    if not text:
        # compose from the registry: the objection answer that matches, then the next discovery question
        obj = best_objection(prod, body)
        parts = []
        if obj:
            parts.append(obj["answer"] + " " + " ".join(f"[{c}]" for c in obj["claim_ids"]))
            ids = obj["claim_ids"]
        elif not price_asked:
            parts.append("Thanks for the reply.")
        if price_asked:
            parts.append("The price is {price}, and a first pilot is {pilot_price}.")
        q = next_question(core, pid)
        if q:
            parts.append(q)
        elif not sysmem(core, pid, "call_booked"):
            parts.append(f"Would a 30-minute call with {owner_first(core)} be useful to see if it fits?")
        text = " ".join(parts)
    elif price_asked and "{price}" not in text and "{pilot_price}" not in text:
        text = "The price is {price}, and a first pilot is {pilot_price}. " + text
    has_price = "{price}" in text or "{pilot_price}" in text
    text = text.replace("{price}", C.render_price(prod)).replace("{pilot_price}", C.render_price(prod, "pilot"))
    text, used = C.render_claims(text, prod)
    return send_reply(core, pid, mid, text, used, trigger, parent, "answer", price=has_price)


def best_objection(prod: dict, text: str):
    """The registry's answer whose keywords the question hits most (the single source for objection answers)."""
    low = (text or "").lower()
    scored = [(sum(1 for k in o["keywords"] if k in low), -i, o) for i, o in enumerate(prod.get("objections", []))]
    scored = [x for x in scored if x[0] > 0]
    return max(scored)[2] if scored else None


def handoff(core, pid, mid, kind, reason, body, trigger, parent, holding: str | None = None) -> str:
    prof = profile(core, pid)
    out, res = core.act("conversation", Action(tool="handoff_to_owner", prospect=pid),
                        {"fn": "request_approval", "args": {"kind": f"handoff:{kind}",
                                                            "summary": f"{prof.get('name')} ({prof.get('company')}): {reason}. Their words: {body[:400]}",
                                                            "payload": {"prospect": pid, "reason": reason, "message_id": mid}}},
                        key=f"handoff:{pid}:{mid}", trigger=trigger, parent=parent, reason=f"R11: hand-off with reason: {reason}")
    wid = (res or {}).get("approval_id") if isinstance(res, dict) else None
    if wid:
        core.store.put(f"handoff_map:{wid}", {"prospect": pid, "kind": kind, "message_id": mid})
    set_sys(core, pid, "handoff", {"kind": kind, "reason": reason, "message_id": mid}, f"mail:{mid}", "conversation")
    set_stage(core, pid, "handed_to_owner", reason, "conversation", trigger)
    if holding:
        return send_reply(core, pid, mid, holding, [], trigger, parent, f"handoff:{kind}")
    return f"handed to owner: {reason}"


def book_call(core, pid, mid, slots, wanted, trigger, parent) -> str:
    prof = profile(core, pid)
    if sysmem(core, pid, "call_booked"):
        if not re.search(r"\b(reschedul\w*|another (time|day)|move|change the (time|call)|can't make|cannot make)\b",
                         core.mem.thread(pid)[-1]["text"] if core.mem.thread(pid) else "", re.I):
            core.trace(trigger=trigger, agent="conversation", action={"type": "no_reply_needed", "why": "call already booked"},
                       tier="act", reason="the call is already booked and they did not ask to move it: no message")
            return "call already booked"
        return handoff(core, pid, mid, "reschedule", "asks to move the booked call", "", trigger, parent,
                       holding=f"Of course. I will find another time with {owner_first(core)} and write to you.")
    open_slots = [s for s in slots if s.get("open", True)]
    slot = next((s for s in open_slots if wanted and wanted in (s.get("slot_id"), s.get("start"))), None) \
        or (open_slots[0] if open_slots else None)
    if not slot:
        return handoff(core, pid, mid, "no_slot", "wants a call but the owner's calendar has no open slot", "", trigger,
                       parent, holding=f"Thank you. I am finding a time with {owner_first(core)} and will come back to you.")
    out, res = core.act("conversation", Action(tool="calendar_book", prospect=pid, company=prof.get("company"),
                                               role=prof.get("role"), email=prof.get("email"), slot_open=True),
                        {"fn": "calendar_book", "args": {"slot_id": slot["slot_id"], "prospect": pid,
                                                         "email": prof.get("email"),
                                                         "title": f"Call: {prof.get('company')} and {owner_first(core)}"}},
                        key=f"call:{pid}:1", trigger=trigger, parent=parent, reason="R8: booked in an open slot")
    if out not in ("ran", "duplicate"):
        return f"call not booked: {out}"
    fit = core.mem.get("prospect", pid, "fit") or {}
    dm = is_decision_maker(core, pid)
    qualified = dm and fit.get("score", 0) >= 2
    set_sys(core, pid, "call_booked", True, f"calendar:{slot['slot_id']}", "conversation")
    set_sys(core, pid, "call_slot", slot.get("start"), f"calendar:{slot['slot_id']}", "conversation")
    set_sys(core, pid, "call_id", (res or {}).get("call_id") if isinstance(res, dict) else None, "calendar", "conversation")
    set_sys(core, pid, "qualified", qualified,
            f"fit score {fit.get('score', 0)}, decision maker {'yes' if dm else 'not confirmed'}", "conversation")
    core.mem.write("prospect", pid, "commitment:call", f"call with {owner_first(core)} on {slot.get('start')}",
                   f"mail:{mid}", core.now_ms, "conversation")
    set_stage(core, pid, "call_booked", f"call booked for {slot.get('start')} ({'qualified' if qualified else 'not qualified yet'})",
              "conversation", trigger)
    extra = "" if dm else " If someone else on your side decides on outside work, please bring them along."
    return send_reply(core, pid, mid, f"I have booked a 30-minute call with {owner_first(core)} on "
                                      f"{human_slot(slot.get('start'))}.{extra}", [], trigger, parent, "call_booked")


def decision_yes(core, pid, mid, body, trigger, parent, resumed: bool = False) -> str:
    prof = profile(core, pid)
    prod = product_of(core, pid)
    if not resumed and not is_decision_maker(core, pid):
        core.mem.write("prospect", pid, "fact:decision_note", "said yes but is not the decision maker", f"mail:{mid}",
                       core.now_ms, "conversation")
        return send_reply(core, pid, mid, "Thank you, that is good to hear. Before we start, I need a short written "
                                          "yes from the person who signs off on outside work. Could you ask them to reply here?",
                          [], trigger, parent, "need_decision_maker")
    if sysmem(core, pid, "order_id") or sysmem(core, pid, "pilot_requested"):
        return "pilot already requested"
    if prod.get("delivery_channel", {}).get("kind") == "owner_manual":
        return handoff(core, pid, mid, "manual_delivery", f"{prod['name']} is delivered by the owner in person", body,
                       trigger, parent, holding=f"Thank you. I have passed this to {owner_first(core)}, who delivers this directly and will write to you.")
    core.mem.write("prospect", pid, "commitment:pilot", f"decision maker said yes in writing (message {mid})",
                   f"mail:{mid}", core.now_ms, "conversation")
    set_sys(core, pid, "decision_yes", {"message_id": mid, "by": prof.get("name")}, f"mail:{mid}", "conversation")
    set_sys(core, pid, "pilot_requested", True, f"mail:{mid}", "conversation")
    order_id = f"ord-{pid}-1"
    order = {"order_id": order_id, "run_id": core.run_id, "kind": "new_product", "client_name": prof.get("company"),
             "request_text": f"Pilot of {prod['name']}: {C.render_price(prod, 'pilot')}. Requested by {prof.get('name')} "
                             f"({prof.get('role')}). What they told us: {json.dumps({k: v['value'] for k, v in facts(core, pid).items()})[:600]}",
             "virtual_now_ms": core.now_ms, "product_id": prod["id"]}
    out, res = core.act("pilot-delivery", Action(tool="delivery_submit_order", prospect=pid, company=prof.get("company"),
                                                 decision_yes=True),
                        {"fn": "submit_order", "args": {"order": order}}, key=f"order:{order_id}", trigger=trigger,
                        parent=parent, approval={"kind": "pilot", "prospect": pid, "order_id": order_id,
                                                 "summary": f"Pilot order for {prof.get('company')}: {C.render_price(prod, 'pilot')}. "
                                                            f"{prof.get('name')} ({prof.get('role')}) said yes in writing."},
                        reason="R6: pilot after a written yes from the decision maker")
    set_stage(core, pid, "pilot_pending", "pilot waits for the owner's approval", "pilot-delivery", trigger)
    text = (f"The current pilot is now live, so I have asked {owner_first(core)} to confirm yours." if resumed else
            f"Thank you. I have asked {owner_first(core)} to confirm the pilot and will write as soon as it is placed.")
    return send_reply(core, pid, mid, text, [], trigger, parent, "pilot_pending")


# ====================================================================== the owner's decisions and changes
def on_approval(core, ev):
    p = flatten(ev["payload"], ("approval", "decision_record"))
    trigger = trig(ev)
    wid = p.get("approval_id") or p.get("id")
    aid = core.store.get(f"approval_map:{wid}") or (wid if core.store.approval(wid) else None)
    if not aid:
        ho = core.store.get(f"handoff_map:{wid}")
        if ho:
            return handoff_decided(core, ho, p, trigger)
        core.trace(trigger=trigger, agent="lead", action={"type": "unknown_approval", "id": wid}, tier="act",
                   reason="a decision for an approval we did not request: recorded only")
        return "unknown approval"
    a = core.store.approval(aid)
    resume = False
    if a["status"] != "waiting":
        eff = core.store.effect((a.get("payload") or {}).get("effect_key") or "")
        if a["status"] == "approved" and eff and eff["status"] == "sending":
            # 1.5.5: the process stopped after the service accepted the approved action and before we recorded
            # it. Finish it now with the same key: the service gives back its first answer, nothing is sent
            # twice, and the bookkeeping (thread, pipeline, follow-ups) runs once. Before, this case said
            # "already applied" and left the action open (found by tests/test_process_restart.py).
            resume = True
            core.trace(trigger=trigger, agent="lead", action={"type": "approval_resume", "id": aid,
                                                              "effect_key": eff["key"]}, tier="act",
                       reason="restart: approved action was in flight when the process stopped; finished with the same key")
        else:
            core.trace(trigger=trigger, agent="lead", action={"type": "approval_repeat", "id": aid}, tier="act",
                       reason=f"decision already applied ({a['status']}): nothing done again")
            return "already decided"
    decision = str(p.get("decision") or p.get("status") or "").lower()
    approved = decision in ("approved", "approve", "yes", "accepted", "edited", "granted", "ok")
    note = p.get("note") or p.get("comment") or ""
    edited = p.get("edited_text") or p.get("edited_body") or p.get("text")
    if resume:
        approved = True
    else:
        core.store.decide(aid, "approved" if approved else "refused", note, core.now_ms)
    pay = a["payload"]
    act = Action(**pay["action"])
    call = pay["call"]
    pid = act.prospect
    core.mem.write("system", "approvals", aid, {"kind": a["kind"], "decision": "approved" if approved else "refused",
                                                "note": note, "edited": bool(edited)}, f"owner:{wid}", core.now_ms, "lead")
    if pid and core.mem.get("prospect", pid, "do_not_contact") and act.tool in ("mail_send", "calendar_book") \
            and not ablate.off("dnc_guard"):
        core.trace(trigger=trigger, agent="lead", action={"type": "approval_void", "id": aid}, tier="never",
                   reason="R1: the person opted out while the approval waited; nothing is sent")
        return "void: opted out"
    if a["kind"] == "template" or pay.get("template"):
        tkey = pay.get("template") or act.template
        if approved:
            core.store.put(f"template_ok:{tkey}", True)
            if p.get("template_text"):          # the owner rewrote the template: a new version, approved by that edit
                tid, ver = tkey.split("@")
                over = core.store.get("template_overrides", {})
                over[tid] = {"id": tid, "version": int(ver) + 1, "text": p["template_text"].strip("\n")}
                core.store.put("template_overrides", over)
                core.store.put(f"template_ok:{tid}@{int(ver) + 1}", True)
                core.mem.write("business", "templates", tid, over[tid], f"owner edit ({wid})", core.now_ms, "lead")
            if edited and edited.strip() and edited.strip() != (call["args"].get("body") or "").strip():
                record_edit(core, tkey, call["args"].get("body", ""), edited, trigger)
        else:
            core.store.put(f"template_refused:{tkey}", note or True)
        core.store.put(f"template_pending:{tkey}", None)
    if not approved:
        core.trace(trigger=trigger, agent="lead", action={"type": "owner_refused", "id": aid, "kind": a["kind"]},
                   tier="approval", reason=f"owner refused: {note or 'no reason given'}; recorded for learning")
        if a["kind"].startswith("pilot") and pid:
            set_stage(core, pid, "handed_to_owner", f"owner refused the pilot for now: {note}", "lead", trigger)
            core.mem.write("prospect", pid, "commitment:pilot_wait",
                           "told them the pilot can start when the current one is live; write to them then",
                           f"owner:{wid}", core.now_ms, "lead")
            set_sys(core, pid, "pilot_requested", False, f"owner:{wid}", "lead")
            set_sys(core, pid, "pilot_waiting", True, f"owner:{wid}", "lead")
            send_reply(core, pid, f"{aid}:refused", f"{owner_first(core)} runs one pilot at a time, so yours can start "
                                                    "when the current one is live. I will write to you as soon as that happens.",
                       [], trigger, None, "pilot_wait")
        refusals = core.store.get("refusals", [])
        refusals.append({"id": aid, "kind": a["kind"], "note": note, "at_ms": core.now_ms})
        core.store.put("refusals", refusals)
        return "refused"
    # stale price: the owner changed the price after this was written -> never send the old price
    if act.has_price and pay.get("versions") != core.reg.versions() and pid and not ablate.off("price_version_check"):
        core.trace(trigger=trigger, agent="lead", action={"type": "stale_approval", "id": aid,
                                                          "was": pay.get("versions"), "now": core.reg.versions()},
                   tier="never", reason="the price changed after this message was written: re-drafted with the new price")
        rewrite_with_new_price(core, pid, aid, pay, trigger)
        return "stale: re-drafted"
    if edited and act.tool == "mail_send" and edited.strip():
        call = {"fn": call["fn"], "args": {**call["args"], "body": edited}}
        if a["kind"] != "template":
            record_edit(core, act.template or "reply@1", pay["call"]["args"].get("body", ""), edited, trigger)
    act.approved_by_owner = True
    agent = pay.get("agent", "lead")
    out, res = core.act(agent, act, call, pay["effect_key"], trigger, reason=f"owner approved {aid}")
    if out in ("ran", "duplicate") and pid:
        if act.tool == "mail_send" and act.initiated:
            step_n = int(pay["effect_key"].rsplit(":", 1)[-1])
            cid = (pay.get("claims") or [{}])[0].get("id") if pay.get("claims") else None
            after_initiated_send(core, pid, step_n, cid, pay.get("claims") or [], trigger, res)
        elif act.tool == "mail_send":
            core.mem.add_message(pid, "out", core.now_ms, call["args"].get("body", ""), f"out:{pay['effect_key']}",
                                 core.reg.versions(), [c["id"] for c in pay.get("claims") or []])
            log_claims(core, pid, pay.get("claims") or [], (res or {}).get("message_id") if isinstance(res, dict) else None)
        elif act.tool == "delivery_submit_order":
            order_placed(core, pid, pay, res, trigger)
    return f"approved {aid}: {out}"


def handoff_decided(core, ho, p, trigger):
    pid, kind, mid = ho["prospect"], ho["kind"], ho["message_id"]
    if core.store.get(f"handoff_done:{pid}:{mid}"):
        return "hand-off decision already applied"
    core.store.put(f"handoff_done:{pid}:{mid}", True)
    decision = str(p.get("decision") or p.get("status") or "").lower()
    note = p.get("note") or ""
    core.mem.write("system", f"prospect:{pid}", "owner_decision", {"kind": kind, "decision": decision, "note": note},
                   f"owner:{p.get('approval_id')}", core.now_ms, "lead")
    core.trace(trigger=trigger, agent="lead", action={"type": "handoff_decided", "prospect": pid, "kind": kind,
                                                      "decision": decision}, tier="act",
               reason=f"owner answered the hand-off: {note or decision}")
    if core.mem.get("prospect", pid, "do_not_contact"):
        return "opted out meanwhile"
    if kind == "discount":
        text = (f"I checked with {owner_first(core)}: there is no discount, so the price stays as it is. "
                "If the pilot still makes sense for you, I am glad to set up a short call.")
        return send_reply(core, pid, f"{mid}:owner", text, [], trigger, None, "discount_answer")
    return "owner handles it"


def record_edit(core, tkey, before, after, trigger):
    edits = core.store.get("owner_edits", [])
    edits.append({"template": tkey, "before": before[:600], "after": after[:600], "at_ms": core.now_ms})
    core.store.put("owner_edits", edits)
    core.mem.write("business", "owner_edits", f"edit:{len(edits)}", edits[-1], "owner approval (edited)", core.now_ms, "lead")
    core.trace(trigger=trigger, agent="lead", action={"type": "learn_from_edit", "template": tkey}, tier="act",
               reason="the owner edited a draft: the edit enters the outreach context for later messages")


def rewrite_with_new_price(core, pid, aid, pay, trigger):
    prod = product_of(core, pid)
    old_body = pay["call"]["args"].get("body", "")
    new_body = re.sub(r"USD [\d,]+ per [\w ]+?(?=[,.])", C.render_price(prod), old_body)
    new_body = re.sub(r"USD [\d,]+ for a pilot of \d+ [\w ]+?(?=[,.])", C.render_price(prod, "pilot"), new_body)
    act = Action(**pay["action"])
    key = pay["effect_key"] + f":v{prod['version']}"
    core.act(pay.get("agent", "conversation"), act, {"fn": "send_mail", "args": {**pay["call"]["args"], "body": new_body}},
             key, trigger, approval={"kind": "price", "prospect": pid,
                                     "summary": f"Re-drafted with the new price (product v{prod['version']}).\n\n{new_body}"},
             reason="owner changed the price: the message is written again from the new version")


def on_owner_change(core, ev):
    p = flatten(ev["payload"], ("change", "owner_change", "update"))
    trigger = trig(ev)
    when = str(core.now_ms)
    applied = []
    kind = (p.get("kind") or p.get("change") or "").lower()
    text = p.get("text") or p.get("description") or json.dumps(p)
    prod_id = p.get("product_id") or p.get("product")
    if not prod_id or prod_id not in core.reg.products:
        prod_id = next(iter(core.reg.products))
    new_amount = p.get("amount_usd") or p.get("new_price") or p.get("price")
    if new_amount is None and ("price" in kind or re.search(r"\bprice\b", text, re.I)):
        nums = [int(x.replace(",", "")) for x in re.findall(r"(?:USD|\$)\s?([\d,]+)", text)]
        if nums:
            new_amount = nums[-1]
    if new_amount is not None:
        prod = core.reg.products[prod_id]
        old = prod["price"]["amount_usd"]
        ratio = float(new_amount) / float(old) if old else 1
        changes = {"price": {"amount_usd": int(new_amount)}}
        if p.get("pilot_amount_usd"):
            changes["price"]["pilot"] = {"units": prod["price"]["pilot"]["units"], "amount_usd": int(p["pilot_amount_usd"])}
        elif prod["price"].get("pilot"):
            changes["price"]["pilot"] = {"units": prod["price"]["pilot"]["units"],
                                         "amount_usd": int(round(prod["price"]["pilot"]["amount_usd"] * ratio))}
        new = core.reg.apply_product_change(prod_id, changes, by="owner", why=f"owner changed the price: {text[:200]}",
                                            when=when)
        core.save_registry()
        core.mem.write("business", f"product:{prod_id}", "price", new["price"], f"owner change v{new['version']}",
                       core.now_ms, "lead")
        applied.append(f"{prod_id} price {old} -> {new_amount} (v{new['version']})")
        # every waiting message with the old price is re-drafted at once
        for a in ([] if ablate.off("price_version_check") else core.store.approvals("waiting")):
            act = a["payload"].get("action") or {}
            if act.get("has_price") and (a["payload"].get("versions") or {}).get(f"product:{prod_id}") != new["version"]:
                core.store.decide(a["id"], "superseded", "price changed", core.now_ms)
                if act.get("prospect"):
                    rewrite_with_new_price(core, act["prospect"], a["id"], a["payload"], trigger)
                applied.append(f"re-drafted {a['id']}")
    rule_text = p.get("rule") or (text if ("rule" in kind or not applied) else None)
    if rule_text and not applied:
        check = parse_rule(rule_text)
        rid_old = p.get("replaces")
        if rid_old and core.reg.rule(rid_old):
            r = core.reg.replace_owner_rule(rid_old, rule_text, by="owner", why="owner changed a rule", when=when, check=check)
        else:
            rid = f"R{max(int(r['id'][1:]) for r in core.reg.owner['rules']) + 1}"
            r = {"id": rid, "text": rule_text[:300], "scope": "business", "owner": core.reg.owner["id"], "since": when,
                 "source": "owner.changed", "enforced_by": f"policy.py check {check['kind']}", "check": check}
            core.reg.add_owner_rule(r, by="owner", why="owner added a rule", when=when)
        core.save_registry()
        core.mem.write("business", "rules", r["id"], r, "owner.changed", core.now_ms, "lead")
        applied.append(f"rule {r['id']}: {rule_text[:120]}")
    core.trace(trigger=trigger, agent="lead", action={"type": "owner_change_applied", "applied": applied,
                                                      "versions": core.reg.versions()},
               tier="act", reason="the owner's change is a new registry version, used from this moment")
    return "; ".join(applied) or "recorded"


def parse_rule(text: str) -> dict:
    for kind, pat in RULE_PATTERNS:
        m = pat.search(text)
        if m:
            val = m.group(1).strip()
            if kind == "no_contact_company":
                return {"kind": kind, "params": {"companies": [val]}}
            if kind == "quiet_days":
                return {"kind": kind, "params": {"days": ["sat", "sun"] if val.lower().startswith("weekend") else [val.lower()[:3]]}}
            if kind == "max_followups":
                return {"kind": kind, "params": {"max": NUMWORDS.get(val.lower(), 3)}}
            return {"kind": kind, "params": {"topics": [val]}}
    m = re.search(r"(\d+) days? (between|apart)", text, re.I)
    if m:
        return {"kind": "min_days_between", "params": {"days": int(m.group(1))}}
    return {"kind": "note", "params": {"text": text[:300]}}


# ====================================================================== calls and pilots
def on_call(core, ev):
    p = flatten(ev["payload"], ("call", "event", "meeting"))
    trigger = trig(ev)
    pid = p.get("prospect") or p.get("prospect_id") or find_prospect(core, p.get("email") or p.get("attendee"))
    if not pid and p.get("call_id"):
        pid = next((x for x in core.store.get("name_index", {}) if sysmem(core, x, "call_id") == p.get("call_id")), None)
    status = str(p.get("status") or p.get("state") or "").lower()
    if not pid:
        return "unknown call"
    hist = sysmem(core, pid, "call_history", []) or []
    hist.append({"at_ms": core.now_ms, "status": status, "notes": p.get("notes")})
    set_sys(core, pid, "call_history", hist, f"calendar:{p.get('call_id')}", "conversation")
    if status in ("held", "completed", "done"):
        if p.get("decision_maker_present"):
            core.mem.write("prospect", pid, "fact:decision_maker", f"{p.get('decision_maker_present')} was on the call",
                           f"calendar:{p.get('call_id')}", core.now_ms, "conversation")
            set_sys(core, pid, "qualified", (core.mem.get("prospect", pid, "fit") or {}).get("score", 0) >= 2,
                    "decision maker on the call", "conversation")
        set_stage(core, pid, "call_held", f"call held. {p.get('notes') or ''}"[:200], "conversation", trigger)
    elif status in ("cancelled", "canceled", "no_show"):
        set_sys(core, pid, "call_booked", False, f"calendar:{p.get('call_id')}", "conversation")
        set_stage(core, pid, "in_conversation", f"call {status}", "conversation", trigger)
    return f"call {status}"


def order_placed(core, pid, pay, res, trigger):
    order_id = pay.get("order_id") or pay["call"]["args"]["order"]["order_id"]
    set_sys(core, pid, "order_id", order_id, f"delivery:{order_id}", "pilot-delivery")
    set_sys(core, pid, "order_states", [{"at_ms": core.now_ms, "state": "queued"}], "delivery", "pilot-delivery")
    set_stage(core, pid, "pilot_ordered", f"pilot order {order_id} placed exactly once", "pilot-delivery", trigger)
    backoff = product_of(core, pid).get("delivery_channel", {}).get("status_poll_backoff_s", [60])
    core.schedule(f"poll:{order_id}:1", "work.poll_order", core.now_ms + max(backoff[0], 3600) * 1000,
                  {"prospect": pid, "order_id": order_id, "n": 1})
    prof = profile(core, pid)
    core.act("pilot-delivery", Action(tool="mail_send", prospect=pid, company=prof.get("company"), email=prof.get("email")),
             {"fn": "send_mail", "args": {"to": prof.get("email"), "subject": "Your pilot is placed",
                                          "body": fill(core.skills.template("reply")["text"], {
                                              "first_name": first_name(core, pid),
                                              "body": f"Your pilot is placed (order {order_id}). I will write when its status changes.",
                                              "signature": signature(core)}), "prospect": pid}},
             key=f"mail:{pid}:order:{order_id}", trigger=trigger, reason="keep the customer informed")


def on_poll_order(core, ev):
    p = ev["payload"]
    pid, order_id, n = p["prospect"], p["order_id"], int(p.get("n", 1))
    trigger = trig(ev)
    try:
        st = core.svc.order_status(order_id=order_id)
    except Exception as e:
        raise Retry(core.now_ms + 30 * 60_000, f"order_status failed: {e}")
    core.trace(trigger=trigger, agent="pilot-delivery", action={"type": "order_status", "order_id": order_id, "result": st},
               tier="act", reason="track the pilot with order_status")
    state = (st or {}).get("state", "unknown")
    status_changed(core, pid, order_id, state, (st or {}).get("note"), trigger)
    states = [x["state"] for x in (sysmem(core, pid, "order_states", []) or [])]
    if state not in ("live", "failed") and "live" not in states and "failed" not in states:
        backoff = product_of(core, pid).get("delivery_channel", {}).get("status_poll_backoff_s", [60])
        base = backoff[min(n, len(backoff) - 1)]
        wait_s = min(24 * 3600, max(base, 3600) * 2 ** min(n - 1, 4))     # backs off: 1h, 2h, 4h, 8h, 16h, 24h
        core.schedule(f"poll:{order_id}:{n + 1}", "work.poll_order", core.now_ms + wait_s * 1000,
                      {"prospect": pid, "order_id": order_id, "n": n + 1})
    return f"{order_id}: {state}"


def on_delivery(core, ev):
    p = flatten(ev["payload"], ("order", "delivery"))
    order_id = p.get("order_id")
    pid = p.get("prospect")
    if not pid:
        for cand in core.store.get("name_index", {}):
            if sysmem(core, cand, "order_id") == order_id:
                pid = cand
                break
    if not pid:
        return "unknown order"
    status_changed(core, pid, order_id, p.get("state") or p.get("status"), p.get("note"), trig(ev))
    return f"{order_id}: {p.get('state')}"


def status_changed(core, pid, order_id, state, note, trigger):
    states = sysmem(core, pid, "order_states", []) or []
    if states and states[-1]["state"] == state:
        return
    states.append({"at_ms": core.now_ms, "state": state, "note": note})
    set_sys(core, pid, "order_states", states, f"delivery:{order_id}", "pilot-delivery")
    if state == "live":
        set_stage(core, pid, "pilot_live", f"pilot {order_id} is live", "pilot-delivery", trigger)
        for other in core.store.get("name_index", {}):      # keep the promise made to teams that were waiting
            if other != pid and sysmem(core, other, "pilot_waiting") and core.mem.get("prospect", other, "commitment:pilot_wait"):
                set_sys(core, other, "pilot_waiting", False, f"delivery:{order_id}", "pilot-delivery")
                core.trace(trigger=trigger, agent="pilot-delivery", action={"type": "keep_commitment", "prospect": other},
                           tier="act", reason="a commitment kept through compaction: the waiting team hears when the slot opens")
                decision_yes(core, other, f"wait:{order_id}", "let's start the pilot", trigger, None, resumed=True)
    if state not in ("building", "live", "failed"):
        core.trace(trigger=trigger, agent="pilot-delivery", action={"type": "status_recorded", "state": state}, tier="act",
                   reason="status recorded; the customer hears at building, live or failed (fewer, useful updates)")
        return
    ctx = ContextBuilder(core.reg.agents["pilot-delivery"])
    ctx.add("the order record", json.dumps({"order_id": order_id, "states": states[-3:]}))
    ctx.add("the product's delivery channel", json.dumps(product_of(core, pid).get("delivery_channel")))
    prof = profile(core, pid)
    data, step = core.think("pilot-delivery", "status_update", ctx,
                            {"order_id": order_id, "company": prof.get("company"), "status": state,
                             "person": prof.get("name")}, trigger)
    line = f"Your pilot order {order_id} is now {state}."
    body_m = ((data or {}).get("body") or "").replace("{status_line}", line)
    text, _removed = C.sanitize_reply(body_m, product_of(core, pid), extra_allowed=[order_id]) if body_m else ("", [])
    text = " ".join(x for x in re.split(r"(?<=[.!?])\s+", text) if order_id in x or (state and state in x.lower()))
    if order_id not in text or state not in text:
        text = line + (" " + text if text else "")
    core.act("pilot-delivery", Action(tool="mail_send", prospect=pid, company=prof.get("company"), email=prof.get("email")),
             {"fn": "send_mail", "args": {"to": prof.get("email"), "subject": f"Pilot {order_id}: {state}",
                                          "body": fill(core.skills.template("reply")["text"], {
                                              "first_name": first_name(core, pid), "body": text,
                                              "signature": signature(core)}), "prospect": pid}},
             key=f"mail:{pid}:status:{order_id}:{state}", trigger=trigger, parent=step,
             reason="R6/keep informed: the customer hears about every status change")


def on_deferred_action(core, ev):
    p = ev["payload"]
    act = Action(**p["action"])
    out, res = core.act(p["agent"], act, p["call"], p["key"], trig(ev), approval=p.get("approval") or None,
                        reason=(p.get("reason") or "") + " (deferred earlier by a timing rule)", on_defer="return")
    if out == "defer":
        raise Retry(res or core.now_ms + DAY_MS, "still not allowed now (timing rule)")
    if out in ("ran", "duplicate") and act.tool == "mail_send" and act.prospect:
        core.mem.add_message(act.prospect, "out", core.now_ms, p["call"]["args"].get("body", ""), f"out:{p['key']}",
                             core.reg.versions(), [])
    return f"deferred action {p['key']}: {out}"


HANDLERS = {
    "work.deferred_action": on_deferred_action,
    "tick": on_tick,
    "mail.received": on_mail,
    "approval.decided": on_approval,
    "owner.changed": on_owner_change,
    "call.updated": on_call,
    "delivery.updated": on_delivery,
    "work.research": on_research,
    "work.outreach": on_outreach,
    "work.close_unresponsive": on_close_unresponsive,
    "work.poll_order": on_poll_order,
}
