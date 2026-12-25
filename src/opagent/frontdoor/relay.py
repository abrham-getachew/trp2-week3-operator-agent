"""Relay transport: no public URL. The operator front door connects OUT to Sim Hours.

Adapted from my Week 2 harness (src/harness/relay.py in trp2-week2-delivery-harness): same loop,
now for any contract's tools and with every item recorded (secrets masked) in data/relay_items.jsonl.

    connect   https://<sim hours>/api/mcp/relay   with   Authorization: Bearer <SIMHOURS_RELAY_KEY>
    loop      endpoint_inbox_next(wait_s=20) -> {"item": {...}} or {"item": null}
              endpoint_inbox_ack(message_id)
              handle the item by its kind:  call | health | webhook | probe
              endpoint_reply(message_id, output={...})   or   endpoint_reply(message_id, error={...})

An item offered again (same message_id) or a call retried with the same webhook-id gets the FIRST
answer again; nothing runs twice.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import time
from pathlib import Path

from .world import World, WorldError

log = logging.getLogger("relay")
RELAY_URL = os.getenv("RELAY_URL", "https://simhours.10academy.org/api/mcp/relay")
POLLERS = 2
DATA = Path(os.getenv("OPAGENT_DATA", "data"))
SECRET_WORDS = ("token", "secret", "key", "password", "authorization")


def mask(obj, depth: int = 0):
    """A copy with every secret-looking value replaced by its length (for the record only)."""
    if depth > 8:
        return "..."
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if any(w in str(k).lower() for w in SECRET_WORDS) and isinstance(v, str):
                out[k] = f"<masked {len(v)} chars>"
            else:
                out[k] = mask(v, depth + 1)
        return out
    if isinstance(obj, list):
        return [mask(v, depth + 1) for v in obj[:50]]
    if isinstance(obj, str) and len(obj) > 4000:
        return obj[:4000] + f"...<{len(obj)} chars>"
    return obj


def record(name: str, row: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / name).open("a", encoding="utf-8") as f:
        f.write(json.dumps({"wall_ms": int(time.time() * 1000), **mask(row)}, default=str) + "\n")


def _first(d, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return default


async def run_relay(tools: dict, health_tool: str = "describe") -> None:
    key = os.getenv("SIMHOURS_RELAY_KEY") or os.environ["RELAY_KEY"]
    # one connection per poller and one for acks and replies: a failed call closes only its own connection,
    # so it cannot take down another poller's call that has just pulled an item (graded final 1: items came
    # back with delivery 2-4, so earlier copies had been lost on our side)
    state = {"answered": {}, "inflight": {}, "first": True, "reply": World(RELAY_URL, key)}
    # a poller that dies for any reason is started again with a fresh connection: the process must not end
    # because one connection broke (final 3, 25 Dec: the agent stopped answering mid-run while nobody watched)
    tasks = {asyncio.create_task(_poller(i, World(RELAY_URL, key), tools, health_tool, state)): i
             for i in range(POLLERS)}
    while True:
        done, _ = await asyncio.wait(list(tasks), return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            i = tasks.pop(t)
            err = None if t.cancelled() else t.exception()
            log.warning("[poll %d] stopped (%r); starting it again", i, err)
            await asyncio.sleep(2)
            tasks[asyncio.create_task(_poller(i, World(RELAY_URL, key), tools, health_tool, state))] = i


async def _safe_close(relay: World) -> None:
    try:
        await asyncio.wait_for(relay.close(), timeout=5)
    except BaseException:  # noqa: BLE001
        pass


async def _poller(n: int, relay: World, tools: dict, health_tool: str, state: dict) -> None:
    running: set[asyncio.Task] = set()
    while True:
        try:
            res = await relay.call("endpoint_inbox_next", retries=1, wait_s=20)
        except WorldError as e:
            log.warning("[poll %d] relay poll failed: %s", n, e)
            await asyncio.sleep(3)
            continue
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise                      # we are being stopped
            log.warning("[poll %d] relay connection cancelled under us; reconnecting", n)
            await _safe_close(relay)
            await asyncio.sleep(3)
            continue
        except Exception as e:  # noqa: BLE001 - any broken connection: reconnect, never die
            log.warning("[poll %d] relay poll error %r; reconnecting", n, e)
            await _safe_close(relay)
            await asyncio.sleep(3)
            continue
        if state["first"]:
            state["first"] = False
            DATA.mkdir(parents=True, exist_ok=True)
            (DATA / "relay_tools.json").write_text(json.dumps(relay._schemas, indent=2), encoding="utf-8")
            log.info("connected to the relay (%d pollers)", POLLERS)
        item = res.get("item") if isinstance(res, dict) and "item" in res else res
        if not isinstance(item, dict) or not item:
            continue
        t = asyncio.create_task(_handle(state.get("reply") or relay, tools, health_tool, item, state))
        running.add(t)
        t.add_done_callback(running.discard)


async def _handle(relay: World, tools: dict, health_tool: str, item: dict, state: dict) -> None:
    mid = str(_first(item, "message_id", "id", "item_id"))
    kind = str(_first(item, "kind", "type", default="call"))
    record("relay_items.jsonl", {"dir": "in", "item": item})

    async def ack():
        try:
            await relay.call("endpoint_inbox_ack", retries=2, message_id=mid)
        except WorldError as e:
            log.warning("ack %s failed: %s", mid, e)
    asyncio.create_task(ack())

    payload = _first(item, "payload", "request", "body", default=None)
    payload = payload if isinstance(payload, dict) else {}
    src = {**payload, **item}
    wid = str(_first(src, "webhook_id", "webhook-id", default="") or "")
    keys = [f"m:{mid}"] + ([f"w:{wid}"] if wid else [])
    for k in keys:
        if k in state["answered"]:
            return await _reply(relay, mid, state["answered"][k])
        if k in state["inflight"]:
            out = await asyncio.shield(state["inflight"][k])
            return await _reply(relay, mid, out)
    fut = asyncio.get_running_loop().create_future()
    for k in keys:
        state["inflight"][k] = fut
    try:
        if kind == "health":
            out = await call_tool(tools, health_tool, {})
        elif kind in ("probe", "ping"):
            out = {"ok": True}
        elif kind == "webhook" and "deliver" in tools and not _first(src, "tool", "name", "method"):
            body = item.get("body") if isinstance(item.get("body"), dict) else {}
            data = body.get("data") if isinstance(body.get("data"), dict) else body
            etype = str(item.get("type") or body.get("type") or "webhook")
            out = await call_tool(tools, "deliver", {"kind": etype, "event_id": wid or mid, "payload": data,
                                                     "virtual_now": None, "_webhook_id": wid})
        else:
            tool = _first(src, "tool", "name", "method")
            args = _first(src, "arguments", "args", "input", "params", default={}) or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            if wid and isinstance(args, dict):
                args = {**args, "_webhook_id": wid}
            out = await call_tool(tools, str(tool), args)
    except Exception as e:
        log.exception("relay item %s (%s) failed", mid, kind)
        out = {"__error__": {"code": "internal_error", "message": str(e)[:300]}}
    for k in keys:
        state["answered"][k] = out
        state["inflight"].pop(k, None)
    if not fut.done():
        fut.set_result(out)
    await _reply(relay, mid, out)


async def call_tool(tools: dict, name: str, args: dict) -> dict:
    fn = tools.get(name)
    if fn is None:
        return {"__error__": {"code": "unknown_tool", "message": name}}
    params = inspect.signature(fn).parameters
    if any(p.kind == p.VAR_KEYWORD for p in params.values()):
        res = fn(**(args or {}))
    else:
        res = fn(**{k: v for k, v in (args or {}).items() if k in params})
    res = await res if inspect.isawaitable(res) else res
    return res if isinstance(res, dict) else {"result": res}


async def _reply(relay: World, mid: str, out: dict) -> None:
    record("relay_items.jsonl", {"dir": "out", "message_id": mid, "output": out})
    try:
        if isinstance(out, dict) and "__error__" in out:
            r = await relay.call("endpoint_reply", retries=3, message_id=mid, error=out["__error__"])
        else:
            r = await relay.call("endpoint_reply", retries=3, message_id=mid, output=out)
        if isinstance(r, dict) and r.get("status") not in (None, "accepted", "duplicate"):
            log.warning("reply %s: %s", mid, r)
    except WorldError as e:
        log.error("reply %s failed: %s", mid, e)
    except Exception as e:  # noqa: BLE001 - the world asks again; the answer is kept in state["answered"]
        log.error("reply %s failed: %r", mid, e)
