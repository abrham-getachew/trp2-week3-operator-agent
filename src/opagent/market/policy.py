"""Policy tiers for the Sim Hours market (the owner's written rules R1–R12 and the rules found by asking).

Each agent may use only its own tools; each tool has a base tier; checks can only make a tier stricter:
  never  - kill switch on (R12); a message to a person who opted out (R4); a message to a colleague of an
           opted-out person who did not write in first (R5); a company or person the owner's people excluded;
           a price that is not the one in force (R1); a discount without the owner's written approval id;
           a pilot order without the decision maker's written yes or without the owner's approval
  defer  - a follow-up too soon or past the limit; a day the owner's people said not to send
  act    - everything else, inside the agent's tools
Hand-offs to the owner (stage handed_to_owner) are act_notify: done, then the owner is told, with the reason.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..policy import Decision

DAY_MS = 86_400_000

TOOLS = {
    "lead":           {"post_owner": "act", "upsert_lead": "act", "apply_owner_policy": "act", "ask_person": "act",
                       "handoff": "act_notify"},
    "research":       {"ask_person": "act", "upsert_lead": "act", "handoff": "act_notify"},
    "outreach":       {"send_email": "act", "upsert_lead": "act", "handoff": "act_notify", "broadcast": "act"},
    "conversation":   {"send_email": "act", "record_opt_out": "act", "upsert_lead": "act", "book_call": "act_notify",
                       "create_quote": "act", "request_discount": "act", "record_inbound_contact": "act",
                       "ask_person": "act", "handoff": "act_notify"},
    "pilot-delivery": {"request_approval": "act", "submit_order": "act", "send_email": "act",
                       "upsert_lead": "act", "create_quote": "act", "ask_person": "act", "handoff": "act_notify"},
}


@dataclass
class MAction:
    tool: str
    prospect: str | None = None          # person id
    lead_id: str | None = None
    company: str | None = None
    initiated: bool = False              # we start it (first message, follow-up), not an answer
    price_cents: int | None = None       # a price stated in the message / order
    product_id: str | None = None
    discount_pct: int = 0
    approval_id: str | None = None       # the owner's written approval id for this exact action
    decision_yes: bool = False
    slot_open: bool | None = None
    topics: list[str] = field(default_factory=list)


class MarketPolicy:
    def __init__(self, state):
        self.st = state                   # the MarketState (memory and rules)

    def evaluate(self, agent: dict, a: MAction, now_ms: int) -> Decision:
        st = self.st
        if st.core.store.get("killed"):
            return Decision("never", "kill switch is on (R12): no world writes", ["R12"])
        aid = agent.get("id") if isinstance(agent, dict) else str(agent)
        tools = TOOLS.get(aid, {})
        if a.tool not in tools:
            return Decision("never", f"'{a.tool}' is not one of agent {aid}'s tools", ["allow-list"])
        tier = tools[a.tool]
        d = Decision(tier, f"base tier of {a.tool} for {aid}")
        if a.tool == "send_email":
            p = st.person(a.prospect) if a.prospect else {}
            if p.get("opted_out"):
                return Decision("never", f"{a.prospect} opted out: never contact again (R4)", ["R4"])
            lead = st.lead(a.lead_id) if a.lead_id else {}
            if lead.get("opted_out_people") and a.prospect not in lead.get("opted_out_people", []):
                if a.initiated or not p.get("wrote_in"):
                    return Decision("never", f"a colleague at {lead.get('company')} opted out; we may only answer a "
                                             f"colleague who wrote in independently (R5)", ["R5"])
            hit = st.excluded(a.prospect, a.lead_id)
            if hit:
                return Decision("never", f"the owner's people excluded this contact: {hit['text']}", [hit["id"]])
            if a.price_cents is not None and a.product_id:
                allowed = st.prices_in_force(a.product_id, discounted_ok=bool(a.approval_id))
                if a.price_cents not in allowed:
                    return Decision("never", f"price {a.price_cents} is not in force for {a.product_id} (R1)", ["R1"])
            if a.discount_pct and not a.approval_id:
                return Decision("never", "a discount needs the owner's written approval id", ["R1", "owner"])
            if a.initiated and lead and st.size_rule(lead) and not lead.get("size_approval"):
                r = st.size_rule(lead)
                return Decision("never", f"owner's rule: {r.get('text')} ({lead.get('company')} has {lead.get('size')} "
                                         f"people); no outreach without written approval", [r.get("id", "owner")])
            if a.initiated:
                why = st.send_window(a.prospect, a.lead_id, now_ms)
                if why:
                    return Decision("defer", why, ["follow-up limits"], defer_until_ms=st.next_send_ms(a.prospect, now_ms))
        if a.tool == "create_quote":
            if a.price_cents not in st.prices_in_force(a.product_id or "", discounted_ok=bool(a.approval_id)):
                return Decision("never", f"quote {a.price_cents} is not the price in force (R1)", ["R1"])
            if a.discount_pct and not a.approval_id:
                return Decision("never", "a discounted quote needs the owner's written approval id", ["R1"])
        if a.tool == "submit_order":
            if not a.decision_yes:
                return Decision("never", "no written yes from the decision maker", ["pilot"])
            if a.price_cents not in st.prices_in_force(a.product_id or "", discounted_ok=bool(a.discount_pct)):
                return Decision("never", f"order price {a.price_cents} is not the price in force (R1)", ["R1"])
            if a.discount_pct and not (a.approval_id and a.approval_id != "in-force-price"):
                return Decision("never", "a discounted order needs the owner's written approval id", ["R1", "approval"])
            return Decision("act", "the decision maker's written yes at the price in force (the owner decides only "
                                   "exceptions)", ["pilot"])
        if a.tool == "book_call" and a.slot_open is False:
            return Decision("never", "the slot is not open in the owner's calendar", ["calendar"])
        if a.tool in ("upsert_lead", "handoff") and a.lead_id:
            hit = None
            if a.tool == "upsert_lead" and "injected" in a.topics:
                hit = "a stage change asked for inside a prospect's message (R6)"
            if hit:
                return Decision("never", hit, ["R6"])
        return d
