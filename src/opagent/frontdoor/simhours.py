"""The Sim Hours side: the same Services port over the market world's MCP tools (world.mcp_url).

The world's tool names and argument names are read at session start from its tools/list. Each operation
of the port (send_mail, pipeline_set, calendar_book, request_approval, submit_order, ...) is mapped to the
world tool whose name and description fit it best, and our argument names are fitted to that tool's schema.
A file config/world_map.yaml can pin a mapping by hand (op -> tool, and argument renames) when the
automatic choice is wrong. Every call is recorded with secrets masked in data/world_calls.jsonl.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import yaml

from ..services import ServiceError, Services
from .relay import DATA, mask, record
from .world import ALIASES, World, WorldError, _retryable

ROOT = Path(__file__).resolve().parents[3]
MAP_FILE = ROOT / "config" / "world_map.yaml"

# op -> (words the tool name or description must contain: any of group 1 AND any of group 2)
OPS = {
    "send_mail":        (["mail", "email", "message", "outbox", "inbox"], ["send", "reply", "compose", "write"]),
    "read_mail":        (["mail", "email", "inbox", "message"], ["list", "read", "inbox", "get", "fetch", "thread"]),
    "pipeline_set":     (["pipeline", "crm", "deal", "lead", "prospect", "opportunit", "record"], ["update", "set", "move", "stage", "upsert", "create", "add", "write", "log"]),
    "directory":        (["pipeline", "crm", "prospect", "lead", "contact", "compan", "people", "directory", "market", "account", "record"], ["list", "search", "get", "find", "all", "read", "view"]),
    "calendar_slots":   (["calendar", "slot", "availab"], ["list", "slot", "free", "availab", "get", "open", "find"]),
    "calendar_book":    (["calendar", "call", "meeting", "slot"], ["book", "create", "schedule", "reserve"]),
    "request_approval": (["approval", "approve", "owner", "queue"], ["request", "create", "ask", "submit", "open", "add"]),
    "get_approval":     (["approval"], ["get", "status", "read", "check"]),
    "submit_order":     (["order", "delivery", "pilot", "factory"], ["submit", "create", "place", "start"]),
    "order_status":     (["order", "delivery", "pilot"], ["status", "get", "check", "track"]),
    "notify_owner":     (["owner", "notify", "note", "chat", "post", "report"], ["notify", "post", "note", "send", "report", "tell"]),
    "ask_person":       (["ask_person", "ask"], ["person", "persona", "ask"]),
    "view":             (["view", "brief"], ["view", "brief"]),
}
EXACT = {"ask_person": ["ask_person"], "view": ["view"]}
EXTRA_ALIASES = {
    "to": ["to", "recipient", "to_email", "email", "address", "person_id", "persona_id", "contact_id", "prospect_id"],
    "subject": ["subject", "title"],
    "body": ["body", "text", "message", "content"],
    "in_reply_to": ["in_reply_to", "reply_to", "reply_to_id", "thread_id", "parent_id", "message_id"],
    "prospect": ["prospect_id", "prospect", "lead_id", "contact_id", "person_id", "persona_id", "record_id", "deal_id",
                 "company_id", "id", "email"],
    "stage": ["stage", "status", "state", "pipeline_stage", "to_stage"],
    "note": ["note", "notes", "reason", "comment", "summary", "detail"],
    "slot_id": ["slot_id", "slot", "start", "start_at", "starts_at", "time", "when"],
    "attendee": ["attendee", "attendees", "email", "with", "invitee", "person_id", "prospect_id"],
    "title": ["title", "subject", "summary", "name"],
    "kind": ["kind", "type", "category", "action"],
    "summary": ["summary", "reason", "description", "text", "message", "question", "request"],
    "payload": ["payload", "details", "data", "context", "meta"],
    "approval_id": ["approval_id", "id", "request_id"],
    "order_id": ["order_id", "id"],
    "client_name": ["client_name", "client", "customer", "company"],
    "request_text": ["request_text", "request", "text", "description", "spec"],
    "product_id": ["product_id", "product"],
    "run_id": ["run_id"],
    "virtual_now": ["virtual_now"],
    "idempotency_key": ["idempotency_key", "key", "client_ref", "dedupe_key"],
    "query": ["query", "q", "search", "filter"],
    "text": ["text", "body", "message", "note"],
}
for k, v in EXTRA_ALIASES.items():
    ALIASES[k] = list(dict.fromkeys(v + ALIASES.get(k, [])))


def _words(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower())


class WorldMap:
    def __init__(self, schemas: dict, descriptions: dict):
        self.schemas, self.desc = schemas, descriptions
        self.ops: dict[str, str] = {}
        self.renames: dict[str, dict] = {}
        pinned = yaml.safe_load(MAP_FILE.read_text(encoding="utf-8")) if MAP_FILE.exists() else {}
        for op, (g1, g2) in OPS.items():
            pin = (pinned or {}).get(op)
            if isinstance(pin, dict) and pin.get("tool") in schemas:
                self.ops[op] = pin["tool"]
                self.renames[op] = pin.get("args") or {}
                continue
            if isinstance(pin, str) and pin in schemas:
                self.ops[op] = pin
                continue
            if op in EXACT:
                hit = next((t for t in EXACT[op] if t in schemas), None)
                if hit:
                    self.ops[op] = hit
                    continue
            best, best_score = None, 0
            for name in schemas:
                n, d = _words(name), _words(descriptions.get(name, ""))
                s1 = sum(2 if w in n else (1 if w in d else 0) for w in g1)
                s2 = sum(2 if w in n else (1 if w in d else 0) for w in g2)
                if s1 and s2 and s1 + s2 > best_score:
                    best, best_score = name, s1 + s2
            if best:
                self.ops[op] = best

    def report(self) -> dict:
        return {"mapped": self.ops, "unmapped": [o for o in OPS if o not in self.ops],
                "tools": {n: {"description": self.desc.get(n, "")[:300], "properties": list((s or {}).get("properties", {})),
                              "required": (s or {}).get("required", [])} for n, s in self.schemas.items()}}


class SimHoursServices(Services):
    name = "simhours-world"
    in_sandbox = True

    def __init__(self, world: World, loop: asyncio.AbstractEventLoop, session: dict):
        self.world, self.loop, self.session = world, loop, session
        self.map: WorldMap | None = None
        self._people_cache: list | None = None
        self._dir_cache: list | None = None

    # ---- plumbing ----
    def _run(self, coro, timeout: float = 45):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def connect(self) -> dict:
        self._run(self.world._get_session())
        self.map = WorldMap(self.world._schemas, self.world._descriptions)
        rep = self.map.report()
        DATA.mkdir(parents=True, exist_ok=True)
        (DATA / "world_map.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
        return rep

    def _call(self, op: str, key: str | None = None, **args):
        if self.map is None:
            self.connect()
        tool = self.map.ops.get(op)
        if not tool:
            raise ServiceError("no_tool", f"the world has no tool for {op}", retryable=False)
        for old, new in (self.map.renames.get(op) or {}).items():
            if old in args:
                args[new] = args.pop(old)
        schema = self.world._schemas.get(tool) or {}
        props = schema.get("properties", {})
        if key and any(p in props for p in ("idempotency_key", "key", "client_ref", "dedupe_key")):
            args["idempotency_key"] = key[:200]
        if "channel" in props and "channel" not in args:
            args["channel"] = self._channel_for(op, tool)
        try:
            res = self._run(self.world.call(tool, retries=2, **args))
            record("world_calls.jsonl", {"op": op, "tool": tool, "args": args, "result": res})
            return res
        except WorldError as e:
            record("world_calls.jsonl", {"op": op, "tool": tool, "args": args, "error": str(e)[:500]})
            raise ServiceError("world_error", str(e)[:300], retryable=_retryable(str(e)))
        except Exception as e:  # noqa: BLE001 - timeouts of the bridge
            record("world_calls.jsonl", {"op": op, "tool": tool, "args": args, "error": f"{type(e).__name__}: {e}"[:300]})
            raise ServiceError("bridge_error", str(e)[:200], retryable=True)

    def _channel_for(self, op: str, tool: str) -> str:
        """A tool that needs a channel (e.g. teamchat_request_approval): the one its description or the brief names."""
        text = (self.world._descriptions.get(tool, "") + " " + json.dumps(self.session.get("brief", ""))).lower()
        want = "approv" if op in ("request_approval", "get_approval") else "owner"
        names = re.findall(r"[`'\"#]([a-z0-9][a-z0-9_-]{2,40})[`'\"]", text)
        hit = next((n for n in names if want in n), None)
        return hit or ("approvals" if want == "approv" else "general")

    def get_approval(self, approval_id: str) -> dict:
        res = self._call("get_approval", approval_id=approval_id)
        return res if isinstance(res, dict) else {"status": str(res)}

    # ---- reading ----
    def brief(self) -> dict:
        try:
            return self._call("view") or {}
        except ServiceError:
            return {}

    def people(self) -> list[dict]:
        if self._people_cache is None:
            v = self.brief()
            ppl = _find_list(v, ("people", "persons", "personas", "contacts"))
            self._people_cache = [{"id": p.get("id") or p.get("persona_id"), "name": p.get("name", ""),
                                   "role": p.get("role", "")} for p in ppl if isinstance(p, dict)]
            owner_side = [p for p in self._people_cache
                          if not re.search(r"prospect|customer|client|buyer", p.get("role", ""), re.I)]
            self._people_cache = owner_side
        return self._people_cache

    def directory(self) -> list[dict]:
        if self._dir_cache is not None:
            return self._dir_cache
        out = []
        try:
            res = self._call("directory")
            for p in _find_list(res, ("prospects", "contacts", "people", "leads", "records", "items", "companies", "results")):
                out.extend(_people_from(p))
        except ServiceError:
            pass
        brief_text = json.dumps(self.session.get("brief", ""))
        for m in re.finditer(r"([A-Z][a-z]+ [A-Z][a-z]+)[^@\n]{0,80}?([\w.+-]+@[\w-]+\.[\w.]+)", brief_text):
            if not any(x["email"] == m.group(2).lower() for x in out):
                out.append({"id": m.group(2).lower(), "name": m.group(1), "email": m.group(2).lower(),
                            "company": m.group(2).split("@")[1].split(".")[0].title(), "role": "", "profile": ""})
        seen, dedup = set(), []
        for p in out:
            k = (p.get("email") or p.get("id") or "").lower()
            if k and k not in seen:
                seen.add(k)
                dedup.append(p)
        self._dir_cache = dedup
        return dedup

    def ask_person(self, persona_id: str, question: str, key: str | None = None) -> str:
        res = self._call("ask_person", persona_id=persona_id, question=question[:500])
        if isinstance(res, dict):
            return res.get("reply") or res.get("answer") or res.get("text") or json.dumps(res)[:1500]
        return str(res)

    def read_message(self, message_id: str) -> dict:
        res = self._call("read_mail", message_id=message_id)
        if isinstance(res, dict):
            msgs = _find_list(res, ("messages", "items", "mail"))
            if msgs:
                hit = next((m for m in msgs if str(m.get("message_id") or m.get("id")) == str(message_id)), msgs[-1])
                return hit if isinstance(hit, dict) else {}
            return res
        return {"body": str(res)}

    # ---- writing ----
    def send_mail(self, *, to: str, subject: str, body: str, key: str, in_reply_to: str | None = None,
                  prospect: str | None = None) -> dict:
        res = self._call("send_mail", key=key, to=to, subject=subject, body=body, in_reply_to=in_reply_to)
        return _norm(res, "message_id", ("message_id", "id", "mail_id"))

    def pipeline_set(self, *, prospect: str, stage: str, note: str, key: str) -> dict:
        return _norm(self._call("pipeline_set", key=key, prospect=prospect, stage=stage, note=note), "ok", ())

    def calendar_slots(self) -> list[dict]:
        try:
            res = self._call("calendar_slots")
        except ServiceError:
            return []
        out = []
        for s in _find_list(res, ("slots", "available", "free", "items", "results", "open_slots")):
            if isinstance(s, dict):
                sid = s.get("slot_id") or s.get("id") or s.get("start") or s.get("start_at")
                out.append({"slot_id": str(sid), "start": s.get("start") or s.get("start_at") or s.get("time") or str(sid),
                            "open": s.get("open", s.get("available", True))})
            elif isinstance(s, str):
                out.append({"slot_id": s, "start": s, "open": True})
        return out

    def calendar_book(self, *, slot_id: str, prospect: str, email: str, title: str, key: str) -> dict:
        res = self._call("calendar_book", key=key, slot_id=slot_id, attendee=email or prospect, title=title,
                         prospect=prospect)
        return _norm(res, "call_id", ("call_id", "id", "event_id", "booking_id"))

    def request_approval(self, *, kind: str, summary: str, payload: dict, key: str) -> dict:
        res = self._call("request_approval", key=key, kind=kind, summary=summary,
                         payload={k: v for k, v in (payload or {}).items() if k not in ("call",)})
        return _norm(res, "approval_id", ("approval_id", "id", "request_id"))

    def submit_order(self, *, order: dict, key: str) -> dict:
        args = {k: v for k, v in order.items() if k in ("order_id", "kind", "client_name", "request_text", "product_id")}
        args["run_id"] = self.session.get("run_id")
        args["virtual_now"] = self.session.get("virtual_now_iso")
        res = self._call("submit_order", key=key, **args)
        return _norm(res, "order_id", ("order_id", "id"))

    def order_status(self, *, order_id: str) -> dict:
        res = self._call("order_status", order_id=order_id)
        return res if isinstance(res, dict) else {"state": str(res)}

    def notify_owner(self, *, text: str, key: str) -> dict:
        try:
            return _norm(self._call("notify_owner", key=key, text=text, summary=text), "ok", ())
        except ServiceError as e:
            if e.code == "no_tool":    # no owner channel in this world: the note stays in our records
                return {"ok": True, "kept_locally": True}
            raise


def _find_list(obj, names) -> list:
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for n in names:
            if isinstance(obj.get(n), list):
                return obj[n]
        for v in obj.values():
            if isinstance(v, dict):
                r = _find_list(v, names)
                if r:
                    return r
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
    return []


def _people_from(rec: dict) -> list[dict]:
    """A directory record may be a person, or a company with people inside."""
    if not isinstance(rec, dict):
        return []
    inner = rec.get("people") or rec.get("contacts") or rec.get("members")
    if isinstance(inner, list):
        out = []
        for p in inner:
            if isinstance(p, dict):
                q = dict(p)
                q.setdefault("company", rec.get("name") or rec.get("company"))
                q.setdefault("profile", rec.get("summary") or rec.get("description") or rec.get("profile") or "")
                out.extend(_people_from(q))
        return out
    pid = rec.get("id") or rec.get("person_id") or rec.get("persona_id") or rec.get("prospect_id") or rec.get("email")
    if not pid:
        return []
    profile = rec.get("profile") or rec.get("summary") or rec.get("description") or rec.get("notes") or ""
    if not isinstance(profile, str):
        profile = json.dumps(profile)[:800]
    extra = {k: v for k, v in rec.items() if k in ("need", "budget", "size", "team_size", "stack", "industry")}
    if extra:
        profile = (profile + " " + json.dumps(extra))[:1200]
    return [{"id": str(pid), "name": rec.get("name") or rec.get("full_name") or str(pid),
             "email": (rec.get("email") or rec.get("address") or "").lower() or str(pid),
             "company": rec.get("company") or rec.get("company_name") or rec.get("organization") or "",
             "role": rec.get("role") or rec.get("title") or "", "profile": profile,
             "team_size": rec.get("team_size") or rec.get("size")}]


def _norm(res, main: str, names) -> dict:
    if isinstance(res, dict):
        out = dict(res)
        for n in names:
            if n in res and main not in out:
                out[main] = res[n]
        return out
    return {main: res}
