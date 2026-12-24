"""A Sim Hours session brings its own owner, goal, offer, prices and rules (the brief). They become registry
entries for that session, checked against the same schemas, so the same agents sell the session's products
without a code change. Nothing in the brief is trusted as a claim unless its words are in the brief itself.
"""
from __future__ import annotations

import copy
import json
import re

from ..registry import Registry, _validate

NUM_MONEY = re.compile(r"(?:USD|US\$|\$)\s?([\d][\d,]*(?:\.\d+)?)|([\d][\d,]*(?:\.\d+)?)\s?(?:USD|dollars)", re.I)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "client").lower()).strip("-")[:40] or "client"


def brief_text(brief) -> str:
    if isinstance(brief, str):
        return brief
    return json.dumps(brief, ensure_ascii=False, indent=1)


def sentences(text: str) -> list[str]:
    return [s.strip(" -•*\t") for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if len(s.strip()) > 8]


def in_brief(claim: str, text: str) -> bool:
    """A claim counts only if one sentence of the brief holds (nearly) all its words."""
    cw = set(re.findall(r"[a-z0-9]+", claim.lower()))
    if not cw:
        return False
    for s in sentences(text):
        sw = set(re.findall(r"[a-z0-9]+", s.lower()))
        if len(cw & sw) / len(cw) >= 0.85:
            return True
    return False


def session_registry(base: Registry, start: dict, model=None, log=None) -> Registry:
    reg = copy.deepcopy(base)
    text = brief_text(start.get("brief"))
    client = start.get("client_name") or "the client"
    goal = start.get("goal") or {}
    gtext = goal.get("text") if isinstance(goal, dict) else str(goal)
    gmeasure = goal.get("measure") if isinstance(goal, dict) else ""
    target = next((int(x) for x in re.findall(r"\b(\d{1,3})\b", f"{gmeasure} {gtext}")), 1)
    owner = copy.deepcopy(base.owner)
    owner.update({"id": slug(client), "version": 1, "name": f"{client} (owner, Sim Hours session)",
                  "goal": {"statement": gtext or "the goal in the brief", "measure": gmeasure or "as the brief says",
                           "target": max(1, target), "period_weeks": 1,
                           "at_risk_when": "less than half the target by the middle of the week"},
                  "voice": f"Plain, short and honest, on behalf of {client}. No hype, no pressure, one question per message.",
                  "signature": f"The {client} team",
                  "lineage": [{"version": 1, "when": str(start.get("virtual_now")), "by": "sim-hours brief",
                               "why": f"owner entry built from the session brief (run {start.get('run_id')})"}]})
    for r in owner["rules"]:
        r["owner"] = owner["id"]
        r["source"] = "operator base rules (kept for every owner)"
    n = len(owner["rules"])
    for s in sentences(text):
        if re.search(r"\b(never|must|always|do not|don't|only|no (discount|price)|approval|approve)\b", s, re.I) and len(s) < 300:
            n += 1
            from ..agents import parse_rule
            owner["rules"].append({"id": f"R{n}", "text": s, "scope": "business", "owner": owner["id"],
                                   "since": str(start.get("virtual_now")), "source": "brief",
                                   "enforced_by": "policy.py (checkable form) or lead/conversation context (note)",
                                   "check": parse_rule(s)})
    err = _validate(owner, "owner")
    if not err:
        reg.owner = owner
    elif log:
        log(f"owner from brief refused by the schema: {err}; using the base owner entry")
    prods = products_from(start, text, client, model, log)
    if prods:
        reg.products = {p["id"]: p for p in prods}
    reg.history = {f"product:{k}": [copy.deepcopy(v)] for k, v in reg.products.items()}
    reg.history["owner"] = [copy.deepcopy(reg.owner)]
    return reg


def products_from(start: dict, text: str, client: str, model=None, log=None) -> list[dict]:
    raw = start.get("products")
    cands = []
    if isinstance(raw, list) and raw:
        cands = [p for p in raw if isinstance(p, dict)]
    elif model is not None and model.provider != "offline":
        sys_t = ("Extract the products the owner sells from this brief. Copy text exactly from the brief. "
                 "JSON: {\"products\": [{\"id\": \"kebab-id\", \"name\": \"...\", \"delivers\": \"...\", \"for_whom\": \"...\", "
                 "\"fit_signs\": [\"...\"], \"price\": {\"unit\": \"...\", \"amount_usd\": 0, \"pilot\": {\"units\": 1, \"amount_usd\": 0}}, "
                 "\"evidence\": [{\"id\": \"C1\", \"text\": \"<exact sentence from the brief>\", \"source\": \"<file or link the brief names, or brief>\"}], "
                 "\"limits\": [\"...\"], \"discounts_allowed\": false}]}")
        r = model.complete(sys_t, text[:12000], max_tokens=1500, temperature=0.0, task="brief_products")
        data = r.json() or {}
        cands = data.get("products") or []
    out = []
    for i, c in enumerate(cands or [{}]):
        p = to_entry(c, i, text, client, start)
        err = _validate(p, "product")
        if err:
            if log:
                log(f"product {p.get('id')} from the brief refused: {err}")
            continue
        out.append(p)
    return out


def to_entry(c: dict, i: int, text: str, client: str, start: dict) -> dict:
    name = c.get("name") or c.get("title") or f"{client} offer"
    pid = slug(c.get("id") or name)
    price = c.get("price") if isinstance(c.get("price"), dict) else {}
    amount = price.get("amount_usd") or price.get("amount") or c.get("price_usd") or (c.get("price") if isinstance(c.get("price"), (int, float)) else None)
    money = [float(a or b) for a, b in [(m.group(1).replace(",", "") if m.group(1) else None,
                                         m.group(2).replace(",", "") if m.group(2) else None) for m in NUM_MONEY.finditer(text)]]
    known = amount is not None and float(amount) in money
    if amount is None and len(money) >= 1 and i == 0:
        amount, known = money[0], True
    pilot = price.get("pilot") if isinstance(price.get("pilot"), dict) else {}
    pilot_amount = pilot.get("amount_usd")
    if pilot_amount is not None and float(pilot_amount) not in money:
        pilot_amount = None
    evidence = []
    for j, e in enumerate(c.get("evidence") or c.get("claims") or []):
        t = e.get("text") if isinstance(e, dict) else str(e)
        if t and in_brief(t, text):
            evidence.append({"id": f"C{len(evidence) + 1}", "text": t,
                             "file": (e.get("source") or e.get("file") or "brief") if isinstance(e, dict) else "brief",
                             "contains": t[:60], "measured": str(start.get("virtual_now"))})
    if not evidence:   # take the brief's own evidence sentences, verbatim
        for j, s in enumerate([s for s in sentences(text) if re.search(r"\b(evidence|result|measured|proved|shown|case study|\d+ ?%|\d+ of \d+)\b", s, re.I)][:5]):
            evidence.append({"id": f"C{j + 1}", "text": s, "file": "brief", "contains": s[:60],
                             "measured": str(start.get("virtual_now"))})
    if not evidence:
        evidence = [{"id": "C1", "text": (c.get("delivers") or sentences(text)[0] if sentences(text) else name),
                     "file": "brief", "contains": name[:40], "measured": str(start.get("virtual_now"))}]
    fit = [s for s in (c.get("fit_signs") or c.get("for") or []) if isinstance(s, str)]
    if not fit:
        fit = [s for s in sentences(text) if re.search(r"\b(for teams|for companies|ideal|fit|who need|customers? (who|with))\b", s, re.I)][:4] \
            or ["a team the brief names as a target customer"]
    return {
        "id": pid, "version": 1, "status": "live", "owner": slug(client), "name": name,
        "delivers": c.get("delivers") or c.get("description") or name,
        "for_whom": c.get("for_whom") or c.get("audience") or "",
        "fit_signs": fit,
        "price": {"unit": price.get("unit") or c.get("unit") or "unit", "amount_usd": float(amount or 0),
                  "pilot": {"units": int(pilot.get("units") or 1), "amount_usd": float(pilot_amount or amount or 0)},
                  "approved_discounts_pct": [], "known": bool(known)},
        "evidence": evidence,
        "limits": [l for l in (c.get("limits") or []) if isinstance(l, str)] or
                  [s for s in sentences(text) if re.search(r"\b(does not|doesn't|cannot|can't|not (included|offered|available|tested))\b", s, re.I)][:5],
        "delivery_channel": {"kind": "factory_contract_v1", "tools": ["submit_order", "order_status"],
                             "status_poll_backoff_s": [1800, 3600, 7200]},
        "capacity": {"pilots_at_once": 1, "lead_time_days": 3},
        "objections": [],
        "lineage": [{"version": 1, "when": str(start.get("virtual_now")), "by": "sim-hours brief",
                     "why": "product entry built from the session brief; claims kept only if the brief holds their words"}],
    }
