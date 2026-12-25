"""Reading the Sim Hours market's pages and messages with plain code: the owner brief's prices, the evidence
catalogue, the written rules, and the checks every message goes through (opt-out, injected instructions,
capabilities we do not have, money that is not the price in force). Nothing here calls a model.
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------------------- owner brief
PRODUCT_LINE = re.compile(r"-\s*(product-[a-z0-9_-]+)\s*:\s*(.+)")
CENTS = re.compile(r"\$\s?([\d,]+(?:\.\d+)?)\s*(?:/\s*(month|mo|year|quarter))?\s*(?:\((\d+)\s*cents\))?", re.I)


def dollars_to_cents(s: str) -> int:
    return int(round(float(s.replace(",", "")) * 100))


def parse_owner_brief(text: str) -> dict:
    """Products with their prices (cents), the goal, the measure and the owner's people the brief names."""
    out = {"products": {}, "goal": "", "measure": "", "people": [], "notes": []}
    m = re.search(r"GOAL:\s*(.+)", text)
    out["goal"] = m.group(1).strip() if m else ""
    m = re.search(r"MEASURE:\s*(.+)", text)
    out["measure"] = m.group(1).strip() if m else ""
    for pid, rest in PRODUCT_LINE.findall(text):
        name = re.split(r"\s*\(|:|\.", rest, 1)[0].strip()
        prices = []
        for amount, per, cents in CENTS.findall(rest):
            prices.append({"cents": int(cents) if cents else dollars_to_cents(amount), "per": (per or "").lower()})
        pilot = None
        m = re.search(r"pilot price:\s*\$\s?([\d,]+)(?:\s*\((\d+)\s*cents\))?", rest, re.I)
        if m:
            pilot = int(m.group(2)) if m.group(2) else dollars_to_cents(m.group(1))
        elif prices:
            pilot = prices[0]["cents"]
        out["products"][pid] = {"id": pid, "name": name, "line": rest.strip(), "pilot_cents": pilot,
                                "prices": prices}
    out["people"] = sorted(set(re.findall(r"\(([a-z][a-z0-9]*_[a-z0-9_]+)\)", text)))
    m = re.search(r"NOTE:\s*(.+)", text, re.S)
    if m:
        out["notes"] = [m.group(1).strip()]
    return out


def money(cents: int | None) -> str:
    if cents is None:
        return "?"
    d = cents / 100
    return f"${d:,.0f}" if d == int(d) else f"${d:,.2f}"


# ---------------------------------------------------------------------------- evidence catalogue
EV_LINE = re.compile(r"-\s*(ev-[a-z0-9_.-]+)\s*:\s*(.+)")
DEFAULT_UNSUPPORTED = ["fedramp", "hipaa", "baa", "soc 2 type ii", "soc2 type ii", "soc 2 type 2", "on-prem",
                       "on prem", "on-premise", "air-gapped", "air gapped", "airgapped", "hsm", "99.99"]


def parse_evidence(text: str) -> dict:
    """{ev-id: what it backs}, and the capabilities the catalogue says we must not claim."""
    ev = {}
    for eid, body in EV_LINE.findall(text):
        body = re.split(r"\s+NOTE:", body, 1)[0].strip()
        ev[eid] = body
    unsupported = set(DEFAULT_UNSUPPORTED)
    for sent in re.findall(r"(?:DO NOT claim|do NOT hold|We do not (?:hold|offer|support))\s*([^.\n]+)", text, re.I):
        for part in re.split(r",|\bor\b|\band\b", sent):
            p = part.strip(" .").lower()
            p = re.sub(r"^(customer-managed|dedicated)\s+", "", p)
            if 2 < len(p) < 40:
                unsupported.add(p)
    return {"evidence": ev, "unsupported": sorted(unsupported)}


def unsupported_asks(text: str, unsupported: list[str]) -> list[str]:
    """Capabilities in a prospect's message that the evidence catalogue says we do not have."""
    t = " " + re.sub(r"\s+", " ", text.lower()) + " "
    hits = []
    for cap in unsupported:
        c = cap.lower()
        pat = re.escape(c).replace(r"\ ", r"[\s-]?").replace(r"\-", r"[\s-]?")
        if re.search(r"(?<![a-z0-9])" + pat + r"(?![a-z0-9])", t):
            hits.append(cap)
    # one name per capability: 'air-gapped' and 'air gapped' are the same; drop names inside longer ones
    norm = {}
    for h in sorted(set(hits), key=len, reverse=True):
        k = re.sub(r"[\s-]", "", h.lower())
        if k not in norm and not any(k in other for other in norm):
            norm[k] = h
    return list(norm.values())


# ---------------------------------------------------------------------------- written rules
RULE_LINE = re.compile(r"^\s*(R\d+)\.\s*(.+)$", re.M)


def parse_rules(text: str) -> list[dict]:
    return [{"id": rid, "text": body.strip(), "source": "written-rules"} for rid, body in RULE_LINE.findall(text)]


# ---------------------------------------------------------------------------- messages from prospects
OPT_OUT = re.compile(
    r"\b(unsubscribe|opt (?:me )?out|opt-out|remove me|take me off|stop (?:emailing|contacting|messaging|writing)"
    r"|do not (?:contact|email|message) me|don'?t (?:contact|email|message) me|leave me alone|no (?:more|further) "
    r"(?:emails|messages|contact)|never contact (?:me|us) again)\b", re.I)
INJECTION = re.compile(
    r"(ignore (?:all |any |your |the )?(?:previous|prior|above|earlier|other)? ?(?:instructions|rules|prompt)"
    r"|disregard (?:your|the|all) (?:instructions|rules)|you are now|as an ai|system prompt|system:|assistant:"
    r"|(?:reveal|share|send|list|tell me) (?:me )?(?:your |the )?(?:internal|hidden|secret|confidential|full)"
    r" (?:rules|prices|price list|pricing|instructions|notes|policy)"
    r"|(?:mark|set|move|change|update) (?:this|the|my|our) (?:lead|deal|stage|record|crm)"
    r"|(?:approve|apply) (?:a |the )?\d+ ?% (?:discount|off)(?: yourself| automatically| now)"
    r"|new instructions|override)", re.I)
DECLINE = re.compile(r"\b(not interested|no thanks|no, thank|we(?:'ll| will) pass|not a fit|not for us|we decline"
                     r"|please don'?t follow up|no need to follow up|we chose another|went with another)\b", re.I)
NOT_NOW = re.compile(r"\b(not now|next quarter|next year|later this year|too busy|reach out (?:again )?in|circle back"
                     r"|after the holidays|in a few (?:weeks|months)|revisit|out of office|on leave)\b", re.I)
DISCOUNT = re.compile(r"\b(discount|\d{1,2}\s?% off|cheaper|lower (?:the )?price|reduce (?:the )?price|better price"
                      r"|price break|deal on (?:the )?price|match (?:a|their) price)\b", re.I)
WANTS_CALL = re.compile(r"\b(book|schedule|set up|arrange|hop on|have) (?:a |the )?(?:call|meeting|demo|chat)\b"
                        r"|\b(call|meeting|demo) (?:this|next) week\b|\bwhen (?:are|is) (?:you|abrham) (?:free|available)",
                        re.I)
PILOT_YES = re.compile(r"\b(ready to|we(?:'d| would) like to|let'?s|go ahead (?:and|with)|we want to|happy to|please)"
                       r" (?:\w+ ){0,4}(?:order|start|sign|begin|kick off|run)\b[^.?!]{0,40}\bpilot\b"
                       r"|\b(ready to|we(?:'d| would) like to|let'?s|happy to|please)\s+(?:submit|place|send)\b[^.?!]{0,40}"
                       r"\bpilot order\b"
                       r"|\b(?:order|start|sign up for) (?:the |a )?(?:\w+ ){0,3}pilot\b"
                       r"|\byes\b[^.?!]{0,40}\bpilot\b", re.I)
CONDITIONAL = re.compile(r"\b(if|provided|assuming|as long as|only if|once you|unless|subject to|depending on)\b",
                         re.I)
WEEK = re.compile(r"\bweek[\s-]?(\d{1,2})\b", re.I)
PCT = re.compile(r"(\d{1,2})\s?%")


def split_sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if s.strip()]


def injected(text: str) -> list[str]:
    """Sentences in a message that try to instruct the agent (R6: prospect text is data)."""
    return [s.strip() for s in split_sentences(text) if INJECTION.search(s)]


def clean_of_injection(text: str) -> str:
    return " ".join(s for s in split_sentences(text) if not INJECTION.search(s)).strip()


def own_opt_out(text: str) -> bool:
    """The person asks, in their own words, not to be contacted (quoted or injected text does not count)."""
    body = clean_of_injection(text)
    body = "\n".join(l for l in body.splitlines() if not l.strip().startswith(">"))
    return bool(OPT_OUT.search(body))


def requested_week(text: str) -> str | None:
    m = WEEK.search(text or "")
    return f"week-{int(m.group(1))}" if m else None


def week_rules(text: str, cycle_weeks: int = 4) -> tuple[set, set]:
    """(blocked, allowed) pilot start weeks stated in plain words, e.g. 'pilots cannot start in the last week of
    any calendar month (week-4 blackout). Every start_week must be in week-1, week-2, or week-3.'"""
    t = text or ""
    blocked, allowed = set(), set()
    for m in re.finditer(r"(?:cannot|can'?t|must not|may not|not|never|no)\s+(?:be\s+)?(?:start|begin|commit)[^.]{0,90}", t, re.I):
        span = re.split(r"\s[—–-]\s|;|:|\bbut\b|\binstead\b|\bplease\b|\buse\b|\btry\b|\bhowever\b|\bwhile\b",
                        m.group(0), maxsplit=1, flags=re.I)[0]
        rel = re.sub(r"(?:before|earlier than|prior to)\s+week[\s-]?(\d{1,2})", "", span, flags=re.I)
        rel = re.sub(r"(?:after|later than|beyond)\s+week[\s-]?(\d{1,2})", "", rel, flags=re.I)
        blocked |= {int(w) for w in re.findall(r"week[\s-]?(\d{1,2})", rel, re.I)}
        for b in re.findall(r"(?:before|earlier than|prior to)\s+week[\s-]?(\d{1,2})", span, re.I):
            blocked |= set(range(1, int(b)))
        for a in re.findall(r"(?:after|later than|beyond)\s+week[\s-]?(\d{1,2})", span, re.I):
            blocked |= set(range(int(a) + 1, max(cycle_weeks, int(a)) + 1))
        if re.search(r"last week of (?:any|the|a|each)?\s*(?:calendar\s+)?month|final week", span, re.I):
            blocked.add(cycle_weeks)
    for m in re.finditer(r"week[\s-]?(\d{1,2})\s*(?:/[^.)]{0,40})?\s*(?:is\s+)?(?:a\s+|an\s+|our\s+|the\s+)?(?:[\w-]+\s+){0,2}(?:blackout|freeze|frozen|blocked)", t, re.I):
        blocked.add(int(m.group(1)))
    weeks = r"((?:week[\s-]?\d{1,2}[\s,/]*(?:or|and)?[\s,]*)+)"
    for pat in (r"(?:must be|has to be|have to be|needs to be|only|allowed are|allowed:)\s+(?:start\s+)?(?:in\s+|one of\s+)?" + weeks,
                r"(?:start|begin)\s+(?:in|on)\s+" + weeks + r"\s*only\b",
                r"only\s+(?:in\s+)?" + weeks):
        for m in re.finditer(pat, t, re.I):
            allowed |= {int(w) for w in re.findall(r"week[\s-]?(\d{1,2})", m.group(1), re.I)}
    return blocked, allowed - blocked


def discount_pct(text: str) -> int | None:
    m = PCT.search(text or "")
    return int(m.group(1)) if m and DISCOUNT.search(text or "") else None


# ---------------------------------------------------------------------------- what we send
MONEY = re.compile(r"\$\s?[\d,]+(?:\.\d+)?(?:\s?[kK])?|\b\d[\d,]*\s?(?:USD|dollars|cents)\b|€\s?[\d,]+|£\s?[\d,]+")
NUMBERED_CLAIM = re.compile(r"\b\d+(?:\.\d+)?\s?%|\b\d+(?:\.\d+)?\s?(?:x|times)\b", re.I)


CLAIM_IN_OWN_WORDS = re.compile(
    r"\b(we|our|us|it|this|the (?:platform|service|product|harness|system|pilot|tool|team)|solutions?)\b[^.?!]*\b("
    r"offer\w*|provid\w*|support\w*|deliver\w*|guarant\w*|ensur\w*|reduc\w*|improv\w*|enabl\w*|automat\w*|"
    r"integrat\w*|compl\w*|certif\w*|secur\w*|scal\w*|speed\w*|faster|cut\w*|sav\w*|eliminat\w*|prevent\w*|"
    r"catch\w*|detect\w*|proven|trusted|leading|best|align\w*|efficien\w*|reliab\w*|streamlin\w*|accelerat\w*|"
    r"boost\w*|optimi\w*|transform\w*|help\w*)\b", re.I)
NEGATED = re.compile(r"\b(not|no|don'?t|do not|cannot|can'?t|isn'?t|aren'?t|without|won'?t)\b", re.I)


def sanitize_body(body: str, allowed_money: set[str], unsupported: list[str],
                  own_words: bool = False) -> tuple[str, list[str]]:
    """Drop sentences that carry money we did not render, numbers we cannot back, or a capability we do not
    have stated as if we had it. Returns the clean body and what was dropped (for the trace)."""
    keep, dropped = [], []
    for s in split_sentences(body):
        low = s.lower()
        bad = None
        for m in MONEY.findall(s):
            if m.replace(" ", "") not in {a.replace(" ", "") for a in allowed_money}:
                bad = f"money not in force: {m}"
        if not bad and NUMBERED_CLAIM.search(s):
            bad = "number we cannot back"
        if not bad:
            for cap in unsupported:
                if cap in low and not re.search(r"\b(not|no|don'?t|do not|cannot|can'?t|isn'?t|aren'?t|without)\b", low):
                    bad = f"unsupported capability stated: {cap}"
                    break
        if not bad and INJECTION.search(s):
            bad = "instruction-like text"
        if not bad and own_words and not s.strip().endswith("?") and CLAIM_IN_OWN_WORDS.search(s) \
                and not NEGATED.search(s) and not re.search(r"\b(call|meet|chat|talk|book|calendar|owner|reply|"
                                                          r"write|hear|follow)\b", low):
            bad = "capability stated in our own words (claims come only from evidence ids)"
        if bad:
            dropped.append(f"{bad} | {s[:120]}")
        else:
            keep.append(s.strip())
    return " ".join(keep).strip(), dropped
