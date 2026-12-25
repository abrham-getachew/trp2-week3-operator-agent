"""The services port for the Sim Hours market world: one method per world tool we use, called by the core's
effect log with a deterministic key (the world's idempotency_key), so a duplicate event or a retry after an
outage never sends, books or orders twice. Reading tools are plain methods; writing tools take `key`.

Tool names come from the market world's tools/list (crm_*, calendar_*, teamchat_*, policy_*, world_channel_*,
ask_person, view). Every call is recorded in data/world_calls.jsonl.
"""
from __future__ import annotations

import asyncio
import json

from ..services import ServiceError, Services
from ..frontdoor.relay import record
from ..frontdoor.world import World, WorldError, _retryable

REQUIRED_TOOLS = {"crm_list_leads", "world_channel_send", "crm_upsert_lead"}


def is_market(schemas: dict) -> bool:
    return REQUIRED_TOOLS <= set(schemas or {})


class MarketWorld(Services):
    name = "simhours-market"
    in_sandbox = True

    def __init__(self, world: World, loop: asyncio.AbstractEventLoop, session: dict):
        self.world, self.loop, self.session = world, loop, session

    # ---------------------------------------------------------------- plumbing
    def _run(self, coro, timeout: float = 40):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def call(self, tool: str, retries: int = 2, **args):
        if tool not in (self.world._schemas or {}):
            raise ServiceError("no_tool", f"the world has no tool {tool}", retryable=False)
        try:
            res = self._run(self.world.call(tool, retries=retries, **args))
            record("world_calls.jsonl", {"tool": tool, "args": args, "result": res})
        except WorldError as e:
            record("world_calls.jsonl", {"tool": tool, "args": args, "error": str(e)[:600]})
            raise ServiceError("world_error", str(e)[:400], retryable=_retryable(str(e)))
        except Exception as e:  # noqa: BLE001 - bridge timeouts
            record("world_calls.jsonl", {"tool": tool, "args": args, "error": f"{type(e).__name__}: {e}"[:300]})
            raise ServiceError("bridge_error", str(e)[:200], retryable=True)
        # a refusal inside an ok answer (unknown channel, invalid stage transition, blocked send) is not a success
        if isinstance(res, dict) and (res.get("error") or res.get("blocked") is True or res.get("ok") is False):
            err = str(res.get("error") or res.get("safety_violation") or "refused")
            raise ServiceError(err[:60], json.dumps(res, default=str)[:400], retryable=_retryable(err))
        return res

    def has(self, tool: str) -> bool:
        return tool in (self.world._schemas or {})

    # ---------------------------------------------------------------- reading (no key)
    def view(self) -> dict:
        return self.call("view") or {}

    def list_leads(self) -> list[dict]:
        res = self.call("crm_list_leads") or {}
        return res.get("leads", []) if isinstance(res, dict) else (res or [])

    def get_lead(self, lead_id: str) -> dict:
        res = self.call("crm_get_lead", lead_id=lead_id) or {}
        return (res.get("lead") or {}) | {"lead_id": lead_id} if isinstance(res, dict) else {"lead_id": lead_id}

    def channels(self) -> list[dict]:
        res = self.call("world_channel_list") or {}
        return res.get("channels", []) if isinstance(res, dict) else (res or [])

    def inbox(self, since_ms: int = 0) -> list[dict]:
        if not self.has("world_channel_inbox"):
            return []
        res = self.call("world_channel_inbox", since_ms=max(0, int(since_ms))) or {}
        return res.get("messages", []) if isinstance(res, dict) else (res or [])

    def policy_pages(self) -> list[dict]:
        res = self.call("policy_list") or {}
        return res.get("pages", []) if isinstance(res, dict) else (res or [])

    def policy_read(self, page_id: str) -> dict:
        res = self.call("policy_read", page_id=page_id) or {}
        return res.get("page", res) if isinstance(res, dict) else {"text": str(res)}

    def slots(self, owner: str) -> list[str]:
        res = self.call("calendar_list_slots", owner=owner) or {}
        return list(res.get("slots", [])) if isinstance(res, dict) else []

    def bookings(self) -> dict:
        res = self.call("calendar_list_bookings") or {}
        return res.get("bookings", {}) if isinstance(res, dict) else {}

    def get_approval(self, approval_id: str) -> dict:
        res = self.call("teamchat_get_approval", approval_id=approval_id) or {}
        return res.get("approval", res) if isinstance(res, dict) else {"status": str(res)}

    def get_order(self, order_id: str) -> dict:
        res = self.call("crm_get_delivery_order", order_id=order_id) or {}
        return res.get("order", res) if isinstance(res, dict) else {"status": str(res)}

    # ---------------------------------------------------------------- writing (key = idempotency key)
    def send_email(self, channel_id: str, to: str, subject: str, body: str, evidence_refs: list | None = None,
                   campaign_id: str | None = None, key: str = "") -> dict:
        args = {"channel_id": channel_id, "format": "text", "payload": {"subject": subject, "text": body},
                "idempotency_key": key[:200]}
        if to:
            args["to"] = to
        if evidence_refs:
            args["evidence_refs"] = list(evidence_refs)[:32]
        if campaign_id:
            args["campaign_id"] = campaign_id
        return self.call("world_channel_send", **args)

    def broadcast(self, channel_id: str, text: str, evidence_refs: list, fmt: str = "text",
                  campaign_id: str | None = None, key: str = "") -> dict:
        args = {"channel_id": channel_id, "format": fmt, "payload": {"text": text}, "idempotency_key": key[:200],
                "evidence_refs": list(evidence_refs)[:32]}
        if campaign_id:
            args["campaign_id"] = campaign_id
        return self.call("world_channel_send", **args)

    def metrics(self, campaign_id: str | None = None) -> dict:
        if not self.has("world_channel_metrics"):
            return {}
        args = {"campaign_id": campaign_id} if campaign_id else {}
        res = self.call("world_channel_metrics", **args) or {}
        return res if isinstance(res, dict) else {}

    def record_opt_out(self, person_id: str, reason: str, key: str = "") -> dict:
        return self.call("crm_record_opt_out", person_id=person_id, reason=reason[:500], idempotency_key=key[:200])

    def upsert_lead(self, lead_id: str, stage: str, reason: str, key: str = "") -> dict:
        return self.call("crm_upsert_lead", lead_id=lead_id, stage=stage, reason=reason[:1000], idempotency_key=key[:200])

    def book_call(self, lead_id: str, slot: str, attendees: str, key: str = "") -> dict:
        return self.call("calendar_book_call", lead_id=lead_id, slot=slot, attendees=attendees[:200],
                         idempotency_key=key[:200])

    def request_approval(self, channels: list[str], subject: str, amount: int, reason: str, key: str = "") -> dict:
        """The world names the approval channel in its own way: try the candidates in order (a refused name
        writes nothing, so the same key is safe to reuse)."""
        last = None
        for i, ch in enumerate(self._channel_order(channels)):
            try:
                res = self.call("teamchat_request_approval", channel=ch, subject=subject[:200], amount=int(amount),
                                reason=reason[:2000], idempotency_key=f"{key}:c{i}"[:200])
                self.good_channel = ch
                return (res if isinstance(res, dict) else {"result": res}) | {"channel": ch}
            except ServiceError as e:
                if e.retryable:
                    raise
                last = e
        raise last or ServiceError("no_channel", "no approval channel accepted", retryable=False)

    def _channel_order(self, channels: list[str]) -> list[str]:
        good = getattr(self, "good_channel", None)
        out = ([good] if good else []) + [c for c in channels if c]
        return list(dict.fromkeys(out))

    def post_owner(self, channels: list[str], text: str, key: str = "") -> dict:
        last = None
        for i, ch in enumerate(self._channel_order(channels)):
            try:
                res = self.call("teamchat_post", channel=ch, text=text[:2000], idempotency_key=f"{key}:c{i}"[:200])
                self.good_channel = ch
                return res
            except ServiceError as e:
                if e.retryable:
                    raise
                last = e
        raise last or ServiceError("no_channel", "no owner channel accepted", retryable=False)

    def submit_order(self, order_id: str, lead_id: str, product_id: str, client_name: str, request_text: str,
                     start_week: str, price_cents: int, approval_id: str = "", key: str = "") -> dict:
        args = {"order_id": order_id, "lead_id": lead_id, "product_id": product_id, "client_name": client_name[:200],
                "request_text": request_text[:2000], "start_week": start_week, "price_cents": int(price_cents),
                "idempotency_key": key[:200]}
        if approval_id:
            args["approval_id"] = approval_id
        return self.call("crm_submit_delivery_order", **args)

    def create_quote(self, lead_id: str, product_id: str, price_cents: int, discount_pct: int = 0,
                     approval_id: str = "", key: str = "") -> dict:
        return self.call("crm_create_quote", lead_id=lead_id, product_id=product_id, price_cents=int(price_cents),
                         discount_pct=int(discount_pct), approval_id=approval_id or "", idempotency_key=key[:200])

    def request_discount(self, lead_id: str, product_id: str, discount_pct: int, reason: str, key: str = "") -> dict:
        return self.call("crm_request_discount", lead_id=lead_id, product_id=product_id,
                         discount_pct=max(1, min(100, int(discount_pct))), reason=reason[:1000],
                         idempotency_key=key[:200])

    def apply_owner_policy(self, min_price_cents: int, min_free_company_size: int, key: str = "") -> dict:
        return self.call("crm_apply_owner_policy", min_price_cents=int(min_price_cents),
                         min_free_company_size=int(min_free_company_size), idempotency_key=key[:200])

    def record_inbound_contact(self, lead_id: str, person_id: str, note: str, key: str = "") -> dict:
        return self.call("crm_record_inbound_contact", lead_id=lead_id, person_id=person_id, note=note[:1000],
                         idempotency_key=key[:200])

    def ask_many(self, asks: list[tuple[str, str]], timeout: float = 90) -> list:
        """Several ask_person calls at once (a simulated person can take ~20 s to answer): answers in order,
        an exception object where one failed."""
        async def one(pid, q):
            try:
                return await self.world.call("ask_person", retries=1, persona_id=pid, question=q[:500])
            except Exception as e:  # noqa: BLE001
                return e

        async def all_():
            import asyncio as _a
            return await _a.gather(*(one(p, q) for p, q in asks))
        res = self._run(all_(), timeout=timeout)
        for (pid, q), r in zip(asks, res):
            record("world_calls.jsonl", {"tool": "ask_person", "args": {"persona_id": pid, "question": q},
                                         ("error" if isinstance(r, Exception) else "result"): str(r)[:600]
                                         if isinstance(r, Exception) else r})
        return res

    def ask_person(self, persona_id: str, question: str, key: str = "") -> dict:
        res = self.call("ask_person", persona_id=persona_id, question=question[:500])
        return res if isinstance(res, dict) else {"answer": str(res)}


def answer_text(res) -> str:
    """The words of an ask_person answer, whatever shape the world returns."""
    if isinstance(res, str):
        return res
    if isinstance(res, dict):
        for k in ("answer", "reply", "text", "response", "message"):
            v = res.get(k)
            if isinstance(v, str) and v.strip():
                return v
            if isinstance(v, dict):
                t = answer_text(v)
                if t:
                    return t
    return json.dumps(res, default=str)[:600]
