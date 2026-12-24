"""Operator front door, probe mode: answers the operator contract's five tools and records every call.

Used once, before the Market Week, to learn the exact arguments Sim Hours sends (the contract page lists
only the tool names). Every call is written to data/relay_items.jsonl with secrets masked; when a session
gives a world MCP door, its tool list and schemas are saved to data/world_tools.json.
Nothing is sent to anyone: the probe only lists the world's tools.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time

from .relay import record
from .world import World

log = logging.getLogger("probe")
SESSIONS: dict[str, dict] = {}
SEEN: dict[str, dict] = {}
STOPPED = {"value": False}
NAME = os.getenv("OPERATOR_NAME", "abrham-operator")
VERSION = os.getenv("OPERATOR_VERSION", "0.1.0-probe")


def _find(d, *names):
    """First value of any of these keys, searched one level deep too."""
    if not isinstance(d, dict):
        return None
    for n in names:
        if d.get(n) not in (None, ""):
            return d[n]
    for v in d.values():
        if isinstance(v, dict):
            for n in names:
                if v.get(n) not in (None, ""):
                    return v[n]
    return None


def describe(**kw) -> dict:
    record("calls.jsonl", {"tool": "describe", "args": kw})
    return {"contract": "operator", "contract_version": "1", "name": NAME, "version": VERSION,
            "repo_url": os.getenv("REPO_URL", "https://github.com/abrham-getachew/trp2-week3-operator-agent")}


async def start_session(**kw) -> dict:
    record("calls.jsonl", {"tool": "start_session", "args": kw})
    sid = str(_find(kw, "session_id", "run_id", "id") or f"s-{int(time.time())}")
    if sid in SESSIONS:
        return SESSIONS[sid]["answer"]
    url = _find(kw, "mcp_url", "world_mcp_url", "door_url", "url")
    token = _find(kw, "token", "world_token", "door_token", "operator_token", "app_token")
    if isinstance(url, str) and isinstance(token, str):
        asyncio.create_task(_list_world_tools(url, token))
    answer = {"accepted": True, "message": f"session {sid} opened (probe)"}
    SESSIONS[sid] = {"answer": answer, "started": time.time()}
    return answer


async def _list_world_tools(url: str, token: str) -> None:
    try:
        w = World(url, token)
        await w._get_session()
        record("world_tools_seen.jsonl", {"url": url, "tools": list(w._schemas)})
        log.info("world door lists %d tools", len(w._schemas))
        await w.close()
    except Exception as e:  # noqa: BLE001
        record("world_tools_seen.jsonl", {"url": url, "error": str(e)[:300]})


def deliver(**kw) -> dict:
    record("calls.jsonl", {"tool": "deliver", "args": kw})
    eid = str(_find(kw, "event_id", "delivery_id", "request_id", "_webhook_id") or "")
    if eid and eid in SEEN:
        return SEEN[eid]
    out = {"event_id": eid, "status": "handled", "summary": "recorded by the probe"}
    if eid:
        SEEN[eid] = out
    return out


def status(**kw) -> dict:
    record("calls.jsonl", {"tool": "status", "args": kw})
    return {"state": "stopped" if STOPPED["value"] else "idle", "in_flight": [], "memory_version": "0"}


def stop(**kw) -> dict:
    record("calls.jsonl", {"tool": "stop", "args": kw})
    sid = str(_find(kw, "stop_id") or "")
    if sid and sid in SEEN:
        return SEEN[sid]
    STOPPED["value"] = True
    out = {"stopped": True, "open_actions": 0}
    if sid:
        SEEN[sid] = out
    return out


TOOLS = {"describe": describe, "start_session": start_session, "deliver": deliver, "status": status, "stop": stop}
