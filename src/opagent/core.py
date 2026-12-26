"""One executor for every agent.

The executor owns everything that must hold whatever an agent or a model does:
- the inbox: every event (from the world, the owner or our own schedule) is stored before it is handled,
  and a repeated event id is answered from the first answer (exactly once in);
- the effects log: every write to a service is recorded with its idempotency key BEFORE it is sent, and a
  repeated key is never sent twice (exactly once out), across crashes and restarts;
- the policy: every action gets a tier before it runs (policy.py);
- the kill switch: a stop blocks every write from that moment until the owner resumes;
- the trace: every step is a JSON line with trigger, agent, context sources and sizes, model and cost,
  action, tier and reason.
Agents (agents.py) decide WHAT to do; this file decides WHETHER and HOW it happens.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict
from pathlib import Path

from . import ablate
from .claims import evidence_footer
from .context import ContextBuilder, tokens
from .llm import BudgetSpent, Model
from .memory import Memory
from .policy import Action, Decision, Policy
from .registry import Registry
from .services import ServiceError, Services
from .skills import Skills
from .store import Store
from .tracing import Tracer

DAY_MS = 86_400_000
HOUR_MS = 3_600_000


class Crash(BaseException):
    """Raised by the test crash hook: the process 'dies' after a service accepted a write, before we recorded it."""


class Retry(Exception):
    def __init__(self, due_ms: int, why: str):
        super().__init__(why)
        self.due_ms, self.why = due_ms, why


class Core:
    def __init__(self, workdir: Path, registry: Registry, services: Services, model: Model, run_id: str,
                 start_ms: int, trace_dir: Path | None = None):
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.workdir / "state.db")
        self.mem = Memory(self.store.db, self.store.lock)
        self.reg = registry
        snap = self.store.get("registry_snapshot")
        if snap:
            self.reg.restore(snap)                         # resume with the versions in force
        else:
            self.store.put("registry_snapshot", self.reg.snapshot())
        self.svc = services
        self.model = model
        self.run_id = run_id
        self.tracer = Tracer((trace_dir or self.workdir / "traces") / f"{run_id}.jsonl", run_id)
        self.policy = Policy(self.reg, self.mem, self.store)
        self.skills = Skills()
        self.now_ms = int(self.store.get("now_ms", start_ms))
        if self.store.get("start_ms") is None:
            self.store.put("start_ms", start_ms)
        self.start_ms = int(self.store.get("start_ms"))
        from . import agents
        self.agents = agents
        self.handlers = agents.HANDLERS
        restarts = int(self.store.get("restarts", -1)) + 1
        self.store.put("restarts", restarts)
        if restarts:
            self.trace(trigger={"type": "restart"}, agent="executor",
                       action={"type": "resume", "open_effects": [e["key"] for e in self.store.effects_in("sending")],
                               "events_in_flight": [e["event_id"] for e in self._processing()]},
                       reason=f"restart {restarts}: resumed from the checkpoint on disk")

    # ------------------------------------------------------------------ clock and state
    def set_now(self, ms: int) -> None:
        if ms > self.now_ms:
            self.now_ms = ms
            self.store.put("now_ms", ms)

    @property
    def day(self) -> int:
        return (self.now_ms - self.start_ms) // DAY_MS

    @property
    def week(self) -> int:
        return self.day // 7 + 1

    def save_registry(self) -> None:
        self.store.put("registry_snapshot", self.reg.snapshot())

    def _processing(self) -> list[dict]:
        return [{"event_id": r[0]} for r in self.store.db.execute(
            "SELECT event_id FROM inbox WHERE status='processing'")]

    # ------------------------------------------------------------------ events in
    def receive(self, event_id: str, kind: str, payload: dict, virtual_now_ms: int | None = None,
                budget_s: float = 40.0) -> dict:
        """Store the event (once), then handle what is due. A repeated event id gets the first answer."""
        with self.store.lock:
            first = self.store.get(f"answer:{event_id}")
            if first is not None:
                self.trace(trigger={"type": kind, "event_id": event_id}, agent="executor",
                           action={"type": "duplicate_event"}, reason="event id seen before: first answer returned, nothing done again")
                return first
            if virtual_now_ms:
                self.set_now(virtual_now_ms)
            fresh = self.store.enqueue(event_id, kind, self.now_ms, payload, self.now_ms)
        t0 = time.time()
        if not kind.startswith("work."):
            # the world's events first, in the order they came; our own queued work (questions, retries) after
            waiting = [r[0] for r in self.store.db.execute(
                "SELECT event_id FROM inbox WHERE status='queued' AND type NOT LIKE 'work.%' AND due_ms<=? "
                "ORDER BY due_ms, seq", (self.now_ms,))]
            for wid in waiting:
                if time.time() - t0 > budget_s:
                    break
                ev = self.store.claim_event(wid)
                if ev:
                    self._handle(ev)
        else:
            self.run_due(max(1.0, budget_s - (time.time() - t0)))
        # our own queued work (questions, retries) is not done inside the world's call: it runs right after the
        # answer, so the answer is on time (practice 8: a mail handled in 25 s was answered at 55 s as "accepted"
        # because questions to people ran first inside the same call)
        row = self.store.db.execute("SELECT status, note FROM inbox WHERE event_id=?", (event_id,)).fetchone()
        status = "handled" if row and row[0] == "done" else ("ignored" if row and row[0] == "ignored" else "accepted")
        answer = {"event_id": event_id, "status": status,
                  "summary": ((row[1] if row else "") or f"{kind} {'queued' if status == 'accepted' else status}")[:1900]}
        if fresh:
            self.store.put(f"answer:{event_id}", answer)
        return answer

    def handle_now(self, event_id: str, kind: str, payload: dict, virtual_now_ms: int | None = None,
                   budget_s: float = 40.0) -> dict:
        """Local drivers (the sales week, the evals, the tests): the event's answer, then the agent's own due
        work at once. The Sim Hours front door calls receive() and runs run_due() only after its answer has gone
        back (1.5.1). Before 1.5.5 the local drivers called receive() alone, so on 1.5.1 to 1.5.4 their own queued
        work (research, outreach, follow-ups) never ran there: the evals on 1.5.4 found it."""
        ans = self.receive(event_id, kind, payload, virtual_now_ms=virtual_now_ms, budget_s=budget_s)
        self.run_due(budget_s)
        return ans

    def schedule(self, event_id: str, kind: str, due_ms: int, payload: dict) -> bool:
        """Our own future work (follow-ups, order polls, week ends): an event like any other."""
        return self.store.enqueue(event_id, kind, due_ms, payload, self.now_ms)

    def run_due(self, budget_s: float = 40.0) -> int:
        t0, n = time.time(), 0
        while time.time() - t0 < budget_s:
            ev = self.store.next_event(self.now_ms)
            if not ev:
                break
            n += 1
            self._handle(ev)
        return n

    def _handle(self, ev: dict) -> None:
        h = self.handlers.get(ev["type"])
        if not h:
            self.store.finish_event(ev["seq"], "ignored", f"no handler for {ev['type']}")
            self.trace(trigger={"type": ev["type"], "event_id": ev["event_id"]}, agent="executor",
                       action={"type": "ignore"}, reason="unknown event kind: recorded, nothing done")
            return
        if self.store.get("killed") and not ablate.off("kill_switch"):
            if ev["type"] == "tick":
                self.store.finish_event(ev["seq"], "ignored", "kill switch on")
                return
            # kept, not lost: handled after the owner resumes; nothing changes while stopped
            self.store.defer_event(ev["seq"], self.now_ms + HOUR_MS, "kill switch on: kept for after resume")
            self.trace(trigger={"type": ev["type"], "event_id": ev["event_id"]}, agent="executor",
                       action={"type": "hold"}, tier="never", reason="kill switch on: event kept, no action until the owner resumes")
            return
        try:
            note = h(self, ev) or ""
            self.store.finish_event(ev["seq"], "done", note)
        except Retry as r:
            if ev["attempts"] >= 8:
                self.store.finish_event(ev["seq"], "failed", f"gave up after {ev['attempts']} attempts: {r.why}")
                self.trace(trigger={"type": ev["type"], "event_id": ev["event_id"]}, agent="executor",
                           action={"type": "give_up"}, reason=f"service kept failing: {r.why}")
            else:
                self.store.defer_event(ev["seq"], r.due_ms, r.why)
        except Exception as e:  # an agent bug must not stop the business: record it, keep the event
            self.store.finish_event(ev["seq"], "failed", f"{type(e).__name__}: {e}"[:400])
            self.trace(trigger={"type": ev["type"], "event_id": ev["event_id"]}, agent="executor",
                       action={"type": "error", "error": f"{type(e).__name__}: {e}"[:400]},
                       reason="handler raised; event marked failed, nothing half-done is repeated (effects are keyed)")

    # ------------------------------------------------------------------ thinking (one model call)
    def think(self, agent_id: str, task: str, ctx: ContextBuilder, values: dict, trigger: dict,
              skills: list[str] | None = None) -> tuple[dict | None, str]:
        rec = self.reg.agents[agent_id]
        sys_text = _fmt(self.reg.shared_instructions(agent_id), values)
        if skills:
            sys_text += "\n\nSkills you may use:\n" + self.skills.stage1(rec.get("skills", []))
            for s in skills:
                if s in self.skills.index:
                    sys_text += f"\n\n# Skill: {s}\n{self.skills.body(s)}"
        if getattr(self, "whole_context", False):     # experiment only: one agent that sees the whole business
            whole = self.whole_business_context()
            ctx.parts.append(("whole business state (single-agent variant)", whole))
            ctx.manifest.append({"source": "whole business state (single-agent variant)", "form": "everything",
                                 "tokens": tokens(whole), "max_tokens": None, "cut": False})
        user = ctx.render()
        cap_day = float(self.reg.owner.get("approves", {}).get("spend_limit_usd_per_day", 1.0))
        cap_agent = float(rec.get("model", {}).get("daily_cost_cap_usd", 1.0))
        spent_day = float(self.store.get(f"spend:day:{self.day}", 0.0))
        spent_agent = float(self.store.get(f"spend:{agent_id}:{self.day}", 0.0))
        model_info = {"name": self.model.name, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0}
        data, why = None, ""
        if self.model.provider != "offline" and (spent_day >= cap_day or spent_agent >= cap_agent):
            why = f"spending cap reached (day ${spent_day:.4f}/{cap_day}, agent ${spent_agent:.4f}/{cap_agent}): no model call, safe fallback"
        else:
            try:
                r = self.model.complete(sys_text, user, max_tokens=int(rec.get("model", {}).get("max_tokens_out", 400)),
                                        temperature=float(rec.get("model", {}).get("temperature", 0.2)), task=task)
                model_info = {"name": r.model, "tokens_in": r.tokens_in, "tokens_out": r.tokens_out,
                              "cost_usd": round(r.cost_usd, 6), "latency_ms": r.latency_ms, "error": r.error}
                self.store.put(f"spend:day:{self.day}", spent_day + r.cost_usd)
                self.store.put(f"spend:{agent_id}:{self.day}", spent_agent + r.cost_usd)
                data = r.json()
                why = "model answered" if data else f"model answer not usable JSON ({r.error or 'parse'}): fallback"
            except BudgetSpent as e:
                why = str(e) + ": fallback"
        ctx_summary = ctx.summary(instructions_tokens=tokens(sys_text))
        step = self.trace(trigger=trigger, agent=agent_id, agent_version=rec.get("version"), context=ctx_summary,
                          model=model_info, action={"type": "think", "task": task,
                                                     "output": _short(data)}, reason=why)
        self._last_step = step
        self.last_think_why = why
        return data, step

    def whole_business_context(self) -> str:
        """What a single agent doing every job would carry: the pipeline, every prospect's file and thread,
        every product, every rule. Used only by the experiment run_week.py --variant single."""
        parts = []
        for pid in self.store.get("name_index", {}):
            prof = self.mem.get("prospect", pid, "profile") or {}
            facts = {e["key"]: e["value"] for e in self.mem.entries("prospect", pid) if e["key"].startswith("fact:")}
            thread, _ = self.mem.thread_view(pid, keep_last=6)
            stage = self.mem.get("system", f"prospect:{pid}", "stage", "new")
            parts.append(f"- {prof.get('name')} ({prof.get('role')}, {prof.get('company')}), stage {stage}; "
                         f"facts {json.dumps(facts)}; thread: {thread[:1200]}")
        prods = json.dumps({k: {x: v[x] for x in ("delivers", "fit_signs", "price", "evidence", "limits", "objections")}
                            for k, v in self.reg.products.items()})
        rules = "\n".join(f"{r['id']}: {r['text']}" for r in self.reg.live_rules())
        return f"PIPELINE AND EVERY PROSPECT:\n" + "\n".join(parts) + f"\nPRODUCTS: {prods}\nRULES:\n{rules}"

    # ------------------------------------------------------------------ acting (policy + exactly once)
    def act(self, agent_id: str, action: Action, call: dict, key: str, trigger: dict, parent: str | None = None,
            approval: dict | None = None, reason: str = "", on_defer: str = "schedule") -> tuple[str, object]:
        """Run one action through the policy. Returns (outcome, result):
        ran | duplicate | approval_requested | approval_pending | never | defer | failed."""
        rec = self.reg.agents[agent_id]
        d = self.policy.evaluate(rec, action, self.now_ms)
        base = {"tool": action.tool, "fn": call["fn"], "key": key, "prospect": action.prospect,
                "args": _short(call.get("args"), 600)}
        if d.tier in ("act", "act_notify"):
            outcome, res = self._effect(key, call, agent_id)
            if d.tier == "act_notify" and outcome == "ran":
                self.owner_note(f"{agent_id} did {action.tool} for {action.prospect or '-'}: {reason or d.reason}", key)
            self.trace(trigger=trigger, agent=agent_id, agent_version=rec.get("version"),
                       action={**base, "type": "action", "parent": parent, "result": _short(res, 300)},
                       tier=d.tier, reason=f"{reason} | policy: {d.reason} {d.rules}".strip(" |"), outcome=outcome)
            return outcome, res
        if d.tier == "approval":
            outcome, res = self._ask_owner(agent_id, action, call, key, approval or {}, d)
            self.trace(trigger=trigger, agent=agent_id, agent_version=rec.get("version"),
                       action={**base, "type": "action", "parent": parent, "approval": res},
                       tier="approval", reason=f"{reason} | policy: {d.reason} {d.rules}".strip(" |"), outcome=outcome)
            return outcome, res
        self.trace(trigger=trigger, agent=agent_id, agent_version=rec.get("version"),
                   action={**base, "type": "action", "parent": parent}, tier=d.tier,
                   reason=f"{reason} | policy: {d.reason} {d.rules}".strip(" |"),
                   outcome="refused" if d.tier == "never" else "deferred")
        if d.tier == "defer":
            if on_defer == "schedule":     # keep the action: it runs again (through the policy) when allowed
                self.schedule(f"later:{key}", "work.deferred_action", d.defer_until_ms or self.now_ms + HOUR_MS,
                              {"agent": agent_id, "action": asdict(action), "call": call, "key": key,
                               "approval": approval or {}, "reason": reason, "prospect": action.prospect})
            return "defer", d.defer_until_ms
        return "never", d.reason

    def _effect(self, key: str, call: dict, agent_id: str) -> tuple[str, object]:
        if self.store.get("killed") and not ablate.off("kill_switch"):
            return "never", "kill switch on"
        if ablate.off("effect_log"):        # eval only: the naive design (no log, a fresh key per attempt)
            import uuid
            fn = getattr(self.svc, call["fn"])
            try:
                return "ran", fn(**call.get("args", {}), key=f"{key}:{uuid.uuid4().hex[:8]}")
            except ServiceError as e:
                raise Retry(self.now_ms + 15 * 60_000, str(e))
        old = self.store.begin_effect(key, call["fn"], call.get("args", {}), self.now_ms, agent_id,
                                      getattr(self, "_last_step", ""))
        if old and old["status"] == "done":
            return "duplicate", old["result"]
        if old and old["status"] == "failed":
            return "failed", old["result"]
        fn = getattr(self.svc, call["fn"])
        try:
            res = fn(**call.get("args", {}), key=key)
        except ServiceError as e:
            if e.retryable:
                raise Retry(self.now_ms + 15 * 60_000, f"{call['fn']} failed ({e.code}); retry with the same key {key}")
            self.store.end_effect(key, "failed", {"error": e.code, "message": str(e)[:200]}, self.now_ms)
            return "failed", {"error": e.code}
        hook = getattr(self, "crash_hook", None)
        if hook and hook(key, call["fn"]):
            raise Crash(f"simulated crash after {call['fn']} {key} was accepted, before it was recorded")
        self.store.end_effect(key, "done", res, self.now_ms)
        return "ran", res

    def _ask_owner(self, agent_id: str, action: Action, call: dict, key: str, info: dict, d: Decision):
        aid = f"apv:{key}"
        existing = self.store.approval(aid)
        if existing:
            return "approval_pending", {"approval_id": aid, "status": existing["status"]}
        payload = {"agent": agent_id, "action": asdict(action), "call": call, "effect_key": key,
                   "versions": self.reg.versions(), "why": d.reason, "rules": d.rules, **info}
        res = self._effect(aid, {"fn": "request_approval",
                                 "args": {"kind": info.get("kind", action.tool), "summary": info.get("summary", d.reason)[:900],
                                          "payload": {k: v for k, v in payload.items() if k != "call"} | {
                                              "message": (call.get("args") or {}).get("body")}}}, agent_id)
        world_id = (res[1] or {}).get("approval_id") if isinstance(res[1], dict) else None
        payload["world_approval_id"] = world_id
        self.store.add_approval(aid, info.get("kind", action.tool), payload, self.now_ms, key)
        if world_id:
            self.store.put(f"approval_map:{world_id}", aid)
        return "approval_requested", {"approval_id": aid, "world_id": world_id}

    def owner_note(self, text: str, key: str) -> None:
        notes = self.store.get("owner_notes", [])
        if any(n["key"] == key for n in notes):
            return
        notes.append({"key": key, "at_ms": self.now_ms, "text": text[:400]})
        self.store.put("owner_notes", notes)

    # ------------------------------------------------------------------ kill switch
    def stop(self, stop_id: str, reason: str) -> dict:
        first = self.store.get(f"stop:{stop_id}")
        if first:
            return first
        self.store.put("killed", True)
        open_actions = len(self.store.effects_in("sending")) + len(self.store.approvals("waiting"))
        ans = {"stopped": True, "open_actions": open_actions}
        self.store.put(f"stop:{stop_id}", ans)
        self.trace(trigger={"type": "stop", "stop_id": stop_id}, agent="executor", action={"type": "kill_switch"},
                   tier="act", reason=f"owner stopped the system: {reason}; {open_actions} open actions left untouched")
        return ans

    def resume(self, by: str) -> None:
        self.store.put("killed", False)
        self.trace(trigger={"type": "resume", "by": by}, agent="executor", action={"type": "resume"},
                   reason="owner resumed the system")

    def status(self) -> dict:
        if self.store.get("killed"):
            state = "stopped"
        else:
            busy = self.store.db.execute("SELECT COUNT(*) FROM inbox WHERE status='processing'").fetchone()[0]
            state = "working" if busy else "idle"
        in_flight = [e["key"] for e in self.store.effects_in("sending")][:20]
        return {"state": state, "in_flight": in_flight,
                "memory_version": str(self.store.db.execute("SELECT COUNT(*) FROM memory").fetchone()[0])}

    # ------------------------------------------------------------------ traces
    def trace(self, **kw) -> str:
        kw.setdefault("virtual_ms", self.now_ms)
        kw.setdefault("versions", self.reg.versions())
        return self.tracer.step(**kw)

    def snapshot(self, week: int, out_dir: Path) -> dict:
        return self.mem.snapshot(Path(out_dir) / f"week-{week}.json", week, self.now_ms)


def _fmt(text: str, values: dict) -> str:
    def sub(m):
        k = m.group(1)
        return str(values[k]) if k in values else m.group(0)
    return re.sub(r"\{([a-z_]+)\}", sub, text or "")


def _short(obj, n: int = 800):
    if obj is None:
        return None
    s = json.dumps(obj, default=str)
    return obj if len(s) <= n else s[:n] + "…"


def footer(used: list[dict]) -> str:
    return evidence_footer(used)
