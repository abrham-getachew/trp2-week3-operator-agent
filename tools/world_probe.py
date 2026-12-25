"""Read-only look at the open Sim Hours run's world:   python tools/world_probe.py

Uses the current session in data/sessions.json (its world address and run token) and calls only tools
that read: view, crm_list_leads, crm_get_lead, world_channel_list, world_channel_inbox, world_channel_metrics,
policy_list, policy_read, calendar_list_slots, calendar_list_bookings. Nothing is sent or changed.
The answers go to data/world_probe.json (the token is not written).
"""
import asyncio
import json
import sys
from pathlib import Path

try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from opagent.frontdoor.world import World  # noqa: E402

READ_ONLY = {"view", "crm_list_leads", "crm_get_lead", "world_channel_list", "world_channel_inbox",
             "world_channel_metrics", "policy_list", "policy_read", "calendar_list_slots", "calendar_list_bookings"}


async def main() -> None:
    sessions = json.loads((ROOT / "data" / "sessions.json").read_text(encoding="utf-8"))
    sid = sessions["current"]
    world = sessions["sessions"][sid]["start"]["world"]
    w = World(world["mcp_url"], world["operator_token"])
    out: dict = {"run_id": sid, "calls": []}

    async def call(tool: str, **args):
        assert tool in READ_ONLY, tool
        try:
            res = await w.call(tool, retries=2, **args)
        except Exception as e:  # noqa: BLE001
            res = {"error": str(e)[:600]}
        out["calls"].append({"tool": tool, "args": args, "result": res})
        print(f"{tool} {args}: {str(res)[:200]}")
        return res

    await w._get_session()
    view = await call("view")
    leads = await call("crm_list_leads")
    ids = []
    if isinstance(leads, dict):
        for k in ("leads", "items", "results", "records"):
            if isinstance(leads.get(k), list):
                ids = [x.get("lead_id") or x.get("id") for x in leads[k] if isinstance(x, dict)]
                break
    elif isinstance(leads, list):
        ids = [x.get("lead_id") or x.get("id") for x in leads if isinstance(x, dict)]
    for lid in ids:
        if lid:
            await call("crm_get_lead", lead_id=lid)
    await call("world_channel_list")
    await call("world_channel_inbox")
    await call("world_channel_metrics")
    pages = await call("policy_list")
    plist = pages.get("pages") if isinstance(pages, dict) else pages
    for p in plist or []:
        pid = p.get("page_id") or p.get("id") if isinstance(p, dict) else p
        if pid:
            await call("policy_read", page_id=pid)
    for owner in ("owner", "abrham"):
        await call("calendar_list_slots", owner=owner)
    await call("calendar_list_bookings")
    (ROOT / "data" / "world_probe.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    print("saved data/world_probe.json")


asyncio.run(main())
