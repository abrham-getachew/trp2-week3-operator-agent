"""The operator front door (operator contract v1): the five tools Sim Hours calls.

  describe       health check, within 5 s
  start_session  opens a run (idempotent on run_id): builds this session's registry from the brief, connects
                 to the world door, and starts the core; accepts at once, discovery runs in the background
  deliver        one event in virtual time (idempotent on event_id): stored, then handled by the core within
                 the time limit; "accepted" when work is still running after the limit
  status         working | idle | stopped | restarting, with the open effects in flight
  stop           the owner's kill switch (idempotent on stop_id): no write to the world after it

The core runs in one worker thread (events are handled one at a time, in order); world calls go back to
the relay's event loop. Every session's state lives in data/sessions/<run_id>/ and survives a restart:
starting the front door again resumes the open session from its files.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import json
import logging
import os
import threading
import time
from pathlib import Path

from ..core import Core
from ..llm import Model
from ..registry import Registry
from .brief import session_registry
from .relay import DATA, mask, record
from .simhours import SimHoursServices
from .world import World
from ..market.world import MarketWorld, is_market


def use_market(core, svc, start: dict, sess: dict, loop) -> None:
    """Switch a session's core to the market agents: same executor, effect log, memory, traces and kill switch;
    the market's own services port, handlers and policy tiers."""
    from ..market.agents import HANDLERS, MarketState
    from ..market.policy import MarketPolicy
    core.svc = MarketWorld(svc.world, loop, sess)
    core.market = MarketState(core, core.svc, start)
    core.handlers = HANDLERS
    core.policy = MarketPolicy(core.market)
    core.schedule("work.setup:1", "work.setup", core.now_ms, {})

log = logging.getLogger("operator")
NAME = os.getenv("OPERATOR_NAME", "abrham-operator")
from .. import SYSTEM_VERSION  # noqa: E402
VERSION = os.getenv("OPERATOR_VERSION", SYSTEM_VERSION)
ROOT = Path(__file__).resolve().parents[3]
TRACES = ROOT / "traces" / "simhours"
DELIVER_BUDGET_S = float(os.getenv("DELIVER_BUDGET_S", "45"))
SETUP_WAIT_S = float(os.getenv("SETUP_WAIT_S", "55"))
DRAIN_BUDGET_S = float(os.getenv("DRAIN_BUDGET_S", "5"))


def ms_of(iso: str | None) -> int:
    if not iso:
        return int(time.time() * 1000)
    try:
        return int(dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return int(time.time() * 1000)


class FrontDoor:
    def __init__(self):
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="core")
        self.sessions: dict[str, dict] = {}
        self.current: str | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.model = Model()
        self.lock = threading.RLock()
        self._q_lock = threading.Lock()
        self._drain_pending = False
        self._deliver_waiting = 0
        self.index = DATA / "sessions.json"
        self._load()

    # ---- persistence of the open session (so a restart resumes it) ----
    def _load(self):
        if self.index.exists():
            try:
                idx = json.loads(self.index.read_text(encoding="utf-8"))
                self.current = idx.get("current")
                self.sessions = {k: {"start": v["start"], "answer": v["answer"], "core": None, "svc": None}
                                 for k, v in idx.get("sessions", {}).items()}
            except Exception as e:  # noqa: BLE001
                log.warning("could not read %s: %s", self.index, e)

    def _save(self):
        DATA.mkdir(parents=True, exist_ok=True)
        idx = {"current": self.current,
               "sessions": {k: {"start": v["start"], "answer": v["answer"]} for k, v in self.sessions.items()}}
        self.index.write_text(json.dumps(idx, default=str), encoding="utf-8")          # data/ is never committed (.gitignore)

    # ---- the five tools ----
    def describe(self, **kw) -> dict:
        # Only the contract's fields, with their types: extra or differently typed fields fail the health schema
        # (found by Check contract on 24 Dec: a "products" string failed `output_schema`).
        return {"contract": "operator", "contract_version": "1", "name": NAME, "version": VERSION,
                "repo_url": os.getenv("REPO_URL", "https://github.com/abrham-getachew/trp2-week3-operator-agent")}

    async def start_session(self, **kw) -> dict:
        self.loop = asyncio.get_running_loop()
        run_id = str(kw.get("run_id") or "")
        record("calls.jsonl", {"tool": "start_session", "args": kw})
        with self.lock:
            if run_id in self.sessions:
                return self.sessions[run_id]["answer"]
            answer = {"accepted": True, "message": f"session {run_id} accepted; working from the brief"}
            self.sessions[run_id] = {"start": kw, "answer": answer, "core": None, "svc": None}
            self.current = run_id
            self._save()
        # build the core in the worker thread and read the brief / ask the owner's people while Sim Hours waits
        # (at most SETUP_WAIT_S, well inside the 60 s limit): what the owner's people know is learnt at Day 0
        fut = self.pool.submit(self._boot_and_setup, run_id)
        try:
            await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(fut)), timeout=SETUP_WAIT_S)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001 - setup goes on in the background
            pass
        return answer

    def _boot_and_setup(self, run_id: str):
        core = self._boot(run_id)
        if core is not None and getattr(core, "market", None) is not None:
            try:   # the setup work only (it asks the owner's people inside start_session); the rest of the
                   # questions run in short turns, so the world's first events are not kept waiting
                core.run_due(1.0)
            except Exception as e:  # noqa: BLE001
                log.warning("setup failed: %s", e)
            self._more(run_id, core)
        return core

    def _boot(self, run_id: str):
        s = self.sessions[run_id]
        if s.get("core") is not None:
            return s["core"]
        start = s["start"]
        world = start.get("world") or {}
        try:
            base = Registry.load()
            reg = session_registry(base, start, self.model, log=log.warning)
            sess = {"run_id": run_id, "brief": start.get("brief"), "virtual_now_iso": start.get("virtual_now")}
            svc = SimHoursServices(World(world.get("mcp_url", ""), world.get("operator_token", "")), self.loop, sess)
            core = Core(DATA / "sessions" / run_id, reg, svc, self.model, run_id, ms_of(start.get("virtual_now")),
                        trace_dir=TRACES)
            core.store.put("snapshot_dir", str(ROOT / "memory" / "simhours" / run_id))
            core.store.put("session", {"run_id": run_id, "client": start.get("client_name"),
                                       "goal": start.get("goal"), "deadline_at": start.get("deadline_at")})
            s["core"], s["svc"] = core, svc
            if world.get("mcp_url", "").startswith("http"):
                try:
                    rep = svc.connect()
                    if is_market(svc.world._schemas):
                        use_market(core, svc, start, sess, self.loop)
                        s["svc"] = core.svc
                        core.trace(trigger={"type": "start_session", "run_id": run_id}, agent="executor",
                                   action={"type": "market_mode", "tools": sorted(svc.world._schemas)},
                                   reason="the world is the Sim Hours market (crm_*, calendar_*, teamchat_*, "
                                          "world_channel_*): its own agents, tools and policy are used")
                    else:
                        core.trace(trigger={"type": "start_session", "run_id": run_id}, agent="executor",
                                   action={"type": "world_map", "mapped": rep["mapped"], "unmapped": rep["unmapped"]},
                                   reason=f"world door: {len(rep['tools'])} tools; ops mapped to tools")
                except Exception as e:  # noqa: BLE001
                    core.trace(trigger={"type": "start_session", "run_id": run_id}, agent="executor",
                               action={"type": "world_connect_failed", "error": str(e)[:300]},
                               reason="could not reach the world door yet; will retry on the first event")
            core.trace(trigger={"type": "start_session", "run_id": run_id}, agent="lead",
                       action={"type": "session", "client": start.get("client_name"), "products": list(reg.products),
                               "rules": len(reg.owner["rules"]), "versions": reg.versions()},
                       reason="session registry built from the brief and checked against the schemas")
            return core
        except Exception as e:  # noqa: BLE001
            log.exception("boot of %s failed", run_id)
            record("errors.jsonl", {"where": "boot", "run_id": run_id, "error": str(e)[:500]})
            return None

    async def deliver(self, **kw) -> dict:
        record("calls.jsonl", {"tool": "deliver", "args": kw})
        eid = str(kw.get("event_id") or kw.get("_webhook_id") or "")
        kind = str(kw.get("kind") or "")
        payload = kw.get("payload") if isinstance(kw.get("payload"), dict) else {}
        rid = self.current
        if not rid or rid not in self.sessions:
            return {"event_id": eid, "status": "ignored", "summary": "no open session"}
        if self.loop is None:
            self.loop = asyncio.get_running_loop()
        with self._q_lock:
            self._deliver_waiting += 1     # our own queued work steps aside while a world event waits
        fut = self.pool.submit(self._deliver_sync, rid, eid, kind, payload, kw.get("virtual_now"))
        # shield: when we answer "accepted" on time, the job must still run. Without it the timeout cancelled the
        # queued job and the event was lost (graded final 1, 25 Dec: three mails that arrived while the discovery
        # questions held the worker were never handled).
        try:
            out = await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(fut)), timeout=DELIVER_BUDGET_S + 10)
        except asyncio.TimeoutError:
            out = {"event_id": eid, "status": "accepted", "summary": "received; still being handled"}
        return out

    def _deliver_sync(self, rid, eid, kind, payload, vnow):
        with self._q_lock:
            self._deliver_waiting = max(0, self._deliver_waiting - 1)
        core = self._boot(rid)
        if core is None:
            return {"event_id": eid, "status": "deferred", "summary": "session could not start; see errors.jsonl"}
        s = self.sessions[rid]
        if getattr(core, "market", None) is None and isinstance(s.get("svc"), SimHoursServices):
            try:   # the world was not reachable at boot: connect now, and use the market agents if it is the market
                s["svc"].connect()
                if is_market(s["svc"].world._schemas):
                    use_market(core, s["svc"], s["start"], s["svc"].session, self.loop)
                    s["svc"] = core.svc
            except Exception as e:  # noqa: BLE001
                log.warning("world connect on deliver failed: %s", e)
        if s.get("svc") is not None:
            s["svc"].session["virtual_now_iso"] = vnow
        spent0 = self.model.spent
        ans = dict(core.receive(eid, kind, payload, virtual_now_ms=ms_of(vnow) if vnow else None,
                                budget_s=DELIVER_BUDGET_S))
        # The answer holds only the contract's fields (event_id, status, summary): an extra "usage" object made
        # Sim Hours record our answers as null in practice runs 2 and 3 (found in the run log, 25 Dec).
        # Model use is recorded in data/usage.jsonl and in the traces instead.
        record("usage.jsonl", {"event_id": eid, "model": self.model.name,
                               "cost_usd": round(self.model.spent - spent0, 6), "model_calls_total": self.model.calls})
        self._more(rid, core)
        return {"event_id": str(ans.get("event_id") or eid), "status": ans.get("status") or "accepted",
                "summary": str(ans.get("summary") or "")[:1900]}

    def _more(self, rid, core) -> None:
        """Work still due after the answer (a long event, our own scheduled work) keeps running in the worker,
        after the answer has gone back. One drain at a time: before 1.5.2 every answer added another drain, and a
        new event waited behind several of them (final 2: mails answered 'accepted' after 55 s)."""
        row = core.store.db.execute("SELECT MIN(due_ms) FROM inbox WHERE status='queued'").fetchone()
        nxt = row[0] if row else None
        if nxt is not None and nxt <= core.now_ms and not core.store.get("killed"):
            with self._q_lock:
                if self._drain_pending:
                    return
                self._drain_pending = True
            self.pool.submit(self._drain, rid)

    def _drain(self, rid):
        with self._q_lock:
            self._drain_pending = False
            if self._deliver_waiting > 0:
                return          # a world event is waiting: it goes first, and its answer starts the next drain
        core = self._boot(rid)
        if core is None:
            return
        try:   # short turns, so an event that arrives waits for at most one piece of our own work
            n = core.run_due(DRAIN_BUDGET_S)
        except Exception as e:  # noqa: BLE001
            log.warning("drain failed: %s", e)
            return
        if n:
            self._more(rid, core)

    def status(self, **kw) -> dict:
        rid = self.current
        s = self.sessions.get(rid or "")
        core = s.get("core") if s else None
        if core is None:
            return {"state": "idle", "in_flight": [], "memory_version": "0"}
        try:
            return core.status()
        except Exception:  # noqa: BLE001
            return {"state": "working", "in_flight": [], "memory_version": "?"}

    async def stop(self, **kw) -> dict:
        record("calls.jsonl", {"tool": "stop", "args": kw})
        sid = str(kw.get("stop_id") or "")
        rid = self.current
        s = self.sessions.get(rid or "")
        core = s.get("core") if s else None
        if core is None:
            first = self.sessions.setdefault("__stops__", {"start": {}, "answer": {}})["answer"].get(sid)
            if first:
                return first
            ans = {"stopped": True, "open_actions": 0}
            self.sessions["__stops__"]["answer"][sid] = ans
            return ans
        # the kill switch must not wait behind a long event: it writes straight to the store
        return core.stop(sid, str(kw.get("reason") or "stop"))

    def tools(self) -> dict:
        return {"describe": self.describe, "start_session": self.start_session, "deliver": self.deliver,
                "status": self.status, "stop": self.stop}
