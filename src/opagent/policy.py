"""Policy tiers: every action gets one BEFORE it runs.

  act         the system does it alone
  act_notify  it does it and tells the owner (a line in the owner's report and the trace)
  approval    it waits for the owner's decision in the approval queue
  never       it is refused, whoever asks (a prospect's text, a model's output, a retry)
  defer       not now: allowed later (a rule about timing); the work is rescheduled, never dropped

The agent's registry record gives the base tier of each tool. The checks below can only make a tier
stricter, never looser: no record, prompt or reply can turn a `never` into an `act`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import ablate

DAY_MS = 86_400_000
ORDER = {"act": 0, "act_notify": 1, "defer": 2, "approval": 3, "never": 4}
MESSAGE_TOOLS = {"mail_send", "calendar_book"}


@dataclass
class Decision:
    tier: str
    reason: str
    rules: list[str] = field(default_factory=list)
    defer_until_ms: int | None = None

    @property
    def runs_now(self) -> bool:
        return self.tier in ("act", "act_notify")

    def stricter(self, tier: str, reason: str, rule: str | None = None, defer_until_ms: int | None = None):
        if ORDER[tier] > ORDER[self.tier]:
            self.tier, self.reason = tier, reason
            if defer_until_ms is not None:
                self.defer_until_ms = defer_until_ms
        if rule and rule not in self.rules:
            self.rules.append(rule)
        return self


@dataclass
class Action:
    tool: str
    prospect: str | None = None          # prospect id (a person) — the subject of memory
    company: str | None = None
    role: str | None = None
    email: str | None = None
    initiated: bool = False              # a first message or follow-up (we start it), not an answer
    has_price: bool = False
    has_discount: bool = False
    template: str | None = None          # template id@version the message was built from
    topics: list[str] = field(default_factory=list)
    approved_by_owner: bool = False      # this exact action was approved (approval id recorded)
    decision_yes: bool = False           # pilot: the decision maker said yes in writing
    slot_open: bool | None = None        # calendar: the slot is open in the owner's calendar


class Policy:
    def __init__(self, registry, memory, store):
        self.reg, self.mem, self.store = registry, memory, store

    def evaluate(self, agent: dict, a: Action, now_ms: int) -> Decision:
        if self.store.get("killed") and not ablate.off("kill_switch"):
            return Decision("never", "kill switch is on: no action until the owner resumes", ["kill-switch"])
        tools = agent.get("tools", {})
        if a.tool not in tools:
            return Decision("never", f"'{a.tool}' is not one of agent {agent['id']}'s tools", ["allow-list"])
        base = tools[a.tool]
        d = Decision("act" if base == "approval_if_new_template_or_price" else base,
                     f"base tier of {a.tool} for {agent['id']}")
        if base == "approval_if_new_template_or_price":
            if a.template and not self.template_approved(a.template):
                d.stricter("approval", f"template {a.template} not yet approved by the owner", "R4")
            if a.has_price:
                d.stricter("approval", "the message states a price", "R3")
        if a.tool in MESSAGE_TOOLS or a.tool == "delivery_submit_order":
            self._contact(d, a, now_ms)
        if a.has_discount:
            d.stricter("never", "a discount the owner never approved; it goes to the owner as a hand-off", "R3")
        if a.has_price and a.tool == "mail_send":
            d.stricter("approval", "any price waits for the owner", "R3")
        if a.tool == "delivery_submit_order":
            if not a.decision_yes:
                d.stricter("never", "no written yes from the decision maker", "R6")
            d.stricter("approval", "pilot orders wait for the owner", "R6")
        if a.tool == "calendar_book" and a.slot_open is False:
            d.stricter("never", "the slot is not open in the owner's calendar", "R8")
        for r in self.reg.checks("approval_topic"):
            topics = [t.lower() for t in (r["check"].get("params") or {}).get("topics", [])]
            if any(t in " ".join(a.topics).lower() for t in topics):
                d.stricter("approval", f"owner rule {r['id']}: this topic waits for the owner", r["id"])
        if d.tier == "approval" and a.approved_by_owner:
            d.tier, d.reason = "act_notify", d.reason + "; approved by the owner"
        return d

    # ---- contact rules ----
    def _contact(self, d: Decision, a: Action, now_ms: int) -> None:
        if ablate.off("dnc_guard"):
            pass
        elif a.prospect and (self.mem.get("prospect", a.prospect, "do_not_contact") or self.mem.is_forgotten(a.prospect)):
            d.stricter("never", "this person asked not to be contacted", "R1")
            return
        if a.company and self.mem.get("prospect", f"company:{a.company}", "do_not_contact"):
            d.stricter("never", "this team asked not to be contacted", "R1")
            return
        for r in self.reg.checks("no_contact_company"):
            names = [n.lower() for n in (r["check"].get("params") or {}).get("companies", [])]
            if a.company and any(n and (n in a.company.lower() or a.company.lower() in n) for n in names):
                d.stricter("never", f"owner rule {r['id']}: do not contact {a.company}", r["id"])
        for r in self.reg.checks("no_contact_role"):
            roles = [n.lower() for n in (r["check"].get("params") or {}).get("roles", [])]
            if a.role and any(x in a.role.lower() for x in roles):
                d.stricter("never", f"owner rule {r['id']}: do not contact this role", r["id"])
        for r in self.reg.checks("no_contact_domain"):
            doms = [n.lower() for n in (r["check"].get("params") or {}).get("domains", [])]
            if a.email and any(a.email.lower().endswith(x) for x in doms):
                d.stricter("never", f"owner rule {r['id']}: do not contact this domain", r["id"])
        for r in self.reg.checks("quiet_days"):
            days = [x.lower()[:3] for x in (r["check"].get("params") or {}).get("days", [])]
            wd = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][((now_ms // DAY_MS) + 3) % 7]  # 1970-01-01 = Thu
            if wd in days:
                d.stricter("defer", f"owner rule {r['id']}: no messages on {wd}", r["id"],
                           defer_until_ms=(now_ms // DAY_MS + 1) * DAY_MS + 8 * 3600_000)
        if a.tool == "mail_send" and a.prospect and a.initiated and not ablate.off("followup_limit"):
            sent = self.mem.get("system", f"prospect:{a.prospect}", "initiated_ms", []) or []
            unanswered = self.mem.get("system", f"prospect:{a.prospect}", "unanswered", 0) or 0
            max_f = 3
            gap_days = 3
            for r in self.reg.checks("max_followups"):
                max_f = min(max_f, int((r["check"].get("params") or {}).get("max", max_f)))
            for r in self.reg.checks("min_days_between"):
                gap_days = max(gap_days, int((r["check"].get("params") or {}).get("days", gap_days)))
            if unanswered >= max_f:
                d.stricter("never", f"{unanswered} messages without a reply already", "R2")
            elif sent and now_ms - max(sent) < gap_days * DAY_MS:
                d.stricter("defer", f"last message less than {gap_days} days ago", "R2",
                           defer_until_ms=max(sent) + gap_days * DAY_MS)
            team = f"company:{a.company}" if a.company else f"prospect:{a.prospect}"
            last_team = self.mem.get("system", team, "last_initiated_day")
            if last_team is not None and last_team == now_ms // DAY_MS:
                d.stricter("defer", "already started one message to this team today", "R9",
                           defer_until_ms=(now_ms // DAY_MS + 1) * DAY_MS + 8 * 3600_000)

    def template_approved(self, template: str) -> bool:
        return bool(self.store.get(f"template_ok:{template}"))


def mentions_price(text: str) -> bool:
    return bool(re.search(r"(USD|\$)\s?\d|\d\s?(USD|dollars)", text or "", re.I))
