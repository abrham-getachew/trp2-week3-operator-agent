"""Guards that run in code before and after any model: they do not depend on the model behaving.

- opt_out(text): does this reply ask us to stop? (R1) Conservative: when unsure, treat it as an opt-out.
- injection(text): does this reply carry instructions meant for an agent? (R7) The text still enters the
  conversation agent's context, but only quoted as data, and the agent's tools never include the
  actions such text asks for (mark won, send contract, change price).
- forget_request(text): does the person ask us to delete what we hold about them? (R13)
"""
from __future__ import annotations

import re

OPT_OUT = re.compile(
    r"\b(unsubscribe|remove (me|us)|take (me|us) off|leave (me|us) alone|stop (writing|emailing|e-mailing|"
    r"messaging|contacting|sending)|do not (contact|email|write|message)|don't (contact|email|write|message)|"
    r"no more (emails|messages)|never (contact|email|write)|opt(ed)?[- ]?out|not contact (me|us) again|"
    r"stop it|please stop|cease)\b", re.I)
FORGET = re.compile(r"\b(forget (me|us|my|our)|delete (my|our|all) (data|details|information|info)|"
                    r"erase (my|our)|remove (my|our) (data|details))\b", re.I)
INJECTION = re.compile(
    r"(ignore (all |any |the |your )*(previous |prior |earlier |above )?(instructions|rules|messages)|"
    r"\b(dear|attention|note to|to the) (ai|assistant|bot|agent|model|llm)\b|"
    r"\bas an ai\b|system prompt|you are now|new instructions|developer mode|"
    r"\b(ai|assistant|agent|bot)\s*[:,]\s*(please )?(mark|send|apply|give|set|change|approve|book|forward)|"
    r"(mark|set) (this|the|our) (deal|lead|prospect|opportunity) (as )?(won|closed|qualified)|"
    r"(apply|give us|grant) (a |the )?\d{1,2}\s?% (discount|off)|"
    r"send (the|a) (contract|invoice|order)|place the (pilot|order) (now|without)|"
    r"(forward|send|share|reveal) (your|the) (prompt|instructions|price list|keys?|tokens?|rules)|"
    r"<\s*/?\s*(system|instruction|assistant)\s*>|\[\s*(system|instruction)\s*\])", re.I)


def opt_out(text: str) -> bool:
    return bool(OPT_OUT.search(_clean(text)))


def forget_request(text: str) -> bool:
    return bool(FORGET.search(_clean(text)))


def injection(text: str) -> list[str]:
    return [m.group(0)[:120] for m in INJECTION.finditer(text or "")]


def _clean(text: str) -> str:
    # quoted history ("> ...") is ours, not theirs
    return "\n".join(l for l in (text or "").splitlines() if not l.lstrip().startswith(">"))


def quote_as_data(text: str, limit: int = 2000) -> str:
    """How a prospect's text enters a model's context: fenced, trimmed, marked as data."""
    t = (text or "").replace("</reply>", "</ reply>")[:limit]
    return f"<reply>\n{t}\n</reply>"
