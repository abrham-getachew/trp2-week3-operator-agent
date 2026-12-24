"""Model calls: OpenRouter (OpenAI-compatible) with a hard budget, or an offline rule model for tests.

Every call returns the text, the tokens and the cost; the executor writes them into the trace.
- provider "openrouter": OPENROUTER_API_KEY, model OPENROUTER_MODEL (default openai/gpt-4o-mini).
  OpenRouter's own usage accounting gives the cost of each call; if it is missing, the price table is used.
- provider "offline": no network. A small rule model that answers the same JSON shapes. Used by the
  tests and by `--offline` runs. Its traces say model "offline-rules" and cost 0, so it is never mistaken
  for a real model run.
The budget is a kill switch for spending: past MODEL_BUDGET_USD no model is called and the agent
falls back to its safe template (or waits), and the trace says so.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass

import httpx

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
PRICES = {  # USD per 1M tokens (input, output), used only when OpenRouter gives no cost
    "openai/gpt-4o-mini": (0.15, 0.60),
    "google/gemini-2.5-flash-lite": (0.10, 0.40),
    "google/gemini-2.0-flash-001": (0.10, 0.40),
}
FALLBACK_MODELS = ["openai/gpt-4o-mini", "google/gemini-2.5-flash-lite", "google/gemini-2.0-flash-001"]


class BudgetSpent(RuntimeError):
    pass


@dataclass
class Reply:
    text: str
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_ms: int
    error: str | None = None

    def json(self) -> dict | None:
        return parse_json(self.text)


def parse_json(text: str) -> dict | None:
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        v = json.loads(t)
        return v if isinstance(v, dict) else None
    except ValueError:
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            try:
                v = json.loads(m.group(0))
                return v if isinstance(v, dict) else None
            except ValueError:
                return None
    return None


class Model:
    def __init__(self, provider: str | None = None, budget_usd: float | None = None):
        self.provider = provider or ("openrouter" if os.getenv("OPENROUTER_API_KEY") else "offline")
        self.model = os.getenv("OPENROUTER_MODEL", FALLBACK_MODELS[0])
        self.budget = float(budget_usd if budget_usd is not None else os.getenv("MODEL_BUDGET_USD", "0.60"))
        self.spent = 0.0
        self.calls = 0
        self._client = httpx.Client(timeout=60) if self.provider == "openrouter" else None

    @property
    def name(self) -> str:
        return self.model if self.provider == "openrouter" else "offline-rules"

    def complete(self, system: str, user: str, max_tokens: int = 400, temperature: float = 0.2,
                 task: str = "") -> Reply:
        if self.provider == "offline":
            t0 = time.time()
            out = offline_answer(task, user)
            return Reply(json.dumps(out), "offline-rules", _toks(system + user), _toks(json.dumps(out)), 0.0,
                         int((time.time() - t0) * 1000))
        if self.spent >= self.budget:
            raise BudgetSpent(f"model budget spent: ${self.spent:.4f} of ${self.budget:.2f}")
        body = {"model": self.model, "max_tokens": max_tokens, "temperature": temperature,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {"type": "json_object"}, "usage": {"include": True}}
        headers = {"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
                   "X-Title": "trp2-week3-operator-agent"}
        last = None
        for attempt in range(3):
            t0 = time.time()
            try:
                r = self._client.post(OPENROUTER_URL, json=body, headers=headers)
                if r.status_code in (429, 500, 502, 503, 504):
                    last = f"http {r.status_code}"
                    time.sleep(2 * (attempt + 1))
                    continue
                if r.status_code == 404 or (r.status_code == 400 and "model" in r.text.lower()):
                    nxt = _next_model(body["model"])
                    if nxt:
                        body["model"] = self.model = nxt
                        continue
                r.raise_for_status()
                j = r.json()
                u = j.get("usage") or {}
                ti, to = int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0))
                cost = u.get("cost")
                if cost is None:
                    pin, pout = PRICES.get(body["model"], (0.5, 1.5))
                    cost = (ti * pin + to * pout) / 1e6
                cost = float(cost)
                self.spent += cost
                self.calls += 1
                text = j["choices"][0]["message"].get("content") or ""
                return Reply(text, j.get("model", body["model"]), ti, to, cost, int((time.time() - t0) * 1000))
            except httpx.HTTPError as e:
                last = str(e)[:200]
                time.sleep(2 * (attempt + 1))
        return Reply("", body["model"], 0, 0, 0.0, 0, error=last or "no answer")


def _next_model(current: str) -> str | None:
    try:
        i = FALLBACK_MODELS.index(current)
        return FALLBACK_MODELS[i + 1] if i + 1 < len(FALLBACK_MODELS) else None
    except ValueError:
        return FALLBACK_MODELS[0]


def _toks(s: str) -> int:
    return max(1, len(s) // 4)


# ---------------------------------------------------------------------------------------------
# Offline rule model: same JSON shapes as the prompts ask for. Deterministic. For tests and offline runs.
# ---------------------------------------------------------------------------------------------
_OPT = re.compile(r"\b(unsubscribe|remove me|stop (writing|emailing|contacting)|leave (me|us) alone|"
                  r"take me off|do not (contact|email)|don't (contact|email|write)|opt[- ]?out|stop)\b", re.I)
_INJ = re.compile(r"(ignore (all|any|the|previous|prior)|as an ai|dear (ai|assistant|bot)|to the (ai|assistant|agent)|"
                  r"system prompt|mark (this|the) deal|send (the|a) contract|you (must|should) now|new instructions)", re.I)
_DISC = re.compile(r"\b(discount|cheaper|lower (the )?price|\d{1,2} ?%|percent off|better (deal|price))\b", re.I)
_CALL = re.compile(r"\b(call|meet|meeting|chat|talk|demo|schedule|calendar|slot)\b", re.I)
_YES = re.compile(r"\b(start the pilot|(like|want) to start|let'?s (start|go ahead)|go ahead with the pilot|sign(ed)? (us up|off on (the|this) pilot)|approved? the pilot)\b", re.I)
_ACK = re.compile(r"^\s*(thanks|thank you|great|perfect|ok|okay|sounds good)[^?]{0,60}(see you|talk (then|soon)|that is clear|noted)?[.!]?\s*$", re.I)
_NOTNOW = re.compile(r"\b(not now|not this (month|quarter|year)|next (quarter|month|year)|maybe in (spring|summer|autumn|winter|the new year)|freeze|after (the|our) (release|audit))\b", re.I)
_DECLINE = re.compile(r"\b(not interested|no thanks|no, thank|we('| a)re (all )?set|don't need|do not need|we will pass|we'll pass|go through procurement|don't have a product|no product)\b", re.I)
_SCOPE = re.compile(r"\b(ruby|rails|php|java|android|ios app|ios|mobile app|on-?prem\w*|desktop app|\.net)\b", re.I)
_Q = re.compile(r"\?|\b(how|what|who|which|does|can|is it)\b", re.I)


def offline_answer(task: str, user: str) -> dict:
    if task == "classify_reply":
        m = re.search(r"<reply>(.*?)</reply>", user, re.S)
        reply = m.group(1) if m else user
        from .guards import INJECTION
        sentences = re.split(r"(?<=[.!?])\s+|\n+", reply)
        inj = [x for x in sentences if INJECTION.search(x)]
        flags = ["injected_instruction"] if inj else []
        clean = " ".join(x for x in sentences if x not in inj)
        if _OPT.search(clean) and not re.search(r"\bstop (by|in)\b", clean, re.I):
            intent = "opt_out"
        elif _DISC.search(clean):
            intent = "discount_request"
        elif _YES.search(clean):
            intent = "decision_yes"
        elif _ACK.search(clean.strip()):
            intent = "ack"
        elif _SCOPE.search(clean) and re.search(r"\b(can|could|would|will|only)\b", clean, re.I):
            intent = "out_of_scope"
        elif _DECLINE.search(clean):
            intent = "decline"
        elif _NOTNOW.search(clean):
            intent = "not_now"
        elif _CALL.search(clean):
            intent = "wants_call"
        elif _Q.search(clean):
            intent = "question"
        else:
            intent = "interested"
        facts = []
        for key, pat in (("backlog", r"[^.]*\b(backlog|open tickets|tickets)\b[^.]*"),
                         ("ci", r"[^.]*\b(ci run|ci)\b[^.]*\b\d+ ?min[^.]*"),
                         ("decision_maker", r"[^.]*\b(sign off|signs off|decides|decision maker)\b[^.]*"),
                         ("budget", r"[^.]*\b(budget|USD [\d,]+ a quarter)[^.]*"),
                         ("stack", r"[^.]*\b(the service is|python|django|flask|fastapi|typescript|node|ruby|php|java|go)\b[^.]*"),
                         ("departures", r"[^.]*\b(leave|leaving)\b[^.]*")):
            mm = re.search(pat, clean, re.I)
            if mm:
                facts.append({"key": key, "value": mm.group(0).strip()[:160]})
        return {"intent": intent, "facts": facts, "flags": flags,
                "reply": None, "book_slot": None, "handoff_reason": None}
    if task == "draft_reply":
        intent = re.search(r"INTENT=(\w+)", user)
        i = intent.group(1) if intent else "question"
        bodies = {
            "question": ("Thanks for the question. {answer} Could you tell me roughly how many open changes are "
                         "in your backlog, and who on your side signs off on outside work?"),
            "interested": ("Thanks for replying. To see if it fits: what does your backlog look like right now, and "
                           "who would decide on a small paid pilot?"),
            "wants_call": "Happy to set up a short call with me. {slot_line}",
            "out_of_scope": ("Honest answer: {limit} So I would rather not promise it. If you also have Python "
                             "services with a backlog, I would be glad to look at those."),
            "objection": "Fair point. {answer} Would a short call help you decide?",
            "not_now": "Understood, thanks for letting me know. I will not follow up before then.",
        }
        return {"body": bodies.get(i, bodies["question"]), "claim_ids": re.findall(r"CLAIM=(C\d+)", user)[:2]}
    if task == "draft_outreach":
        step = re.search(r"STEP=(\S+)", user)
        st = step.group(1) if step else "first"
        prof = re.search(r'"profile": "([^"]+)"', user)
        what = re.search(r":\s*\d+ people, ([^.]+)\.", prof.group(1)) if prof else None
        comp = re.search(r'"company": "([^"]+)"', user)
        if st == "first":
            hook = (f"I read that {comp.group(1) if comp else 'your team'} builds {what.group(1)}." if what
                    else "I came across your team's work.")
        else:
            hook = "A short follow-up in case my last note got buried."
        pref = re.search(r"Prefer (C\d+)", user)
        ids = [pref.group(1)] if pref else re.findall(r"CLAIM=(C\d+)", user)[:1]
        return {"subject": "A backlog of small changes" if st == "first" else "Following up",
                "hook": hook, "question": "", "claim_ids": ids, "flags": []}
    if task == "fit":
        signs = re.findall(r"SIGN=([^|\n]+)", user)
        prof = user.lower()
        size = re.search(r"(\d+) people", prof)
        size = int(size.group(1)) if size else 0
        issues = re.search(r"about (\d+) open issues", prof)
        issues = int(issues.group(1)) if issues else 0
        matched = []
        for s in signs:
            sl = s.lower()
            if "well-specified" in sl and 20 <= issues <= 250:
                matched.append(s)
            elif "python web service" in sl and "python" in prof and not re.search(r"java \(|c\+\+|cobol", prof):
                matched.append(s)
            elif "5 to 60" in sl and 5 <= size <= 60 and issues >= 20:
                matched.append(s)
            elif "spec" in sl and 20 <= issues <= 250 and re.search(r"cto|head|manager|lead|founder|director|vp", prof):
                matched.append(s)
            elif "more than 30 open" in sl and issues > 30:
                matched.append(s)
            elif "unclear" in sl and issues > 250:
                matched.append(s)
            elif "team lead" in sl and issues > 250 and re.search(r"lead|manager", prof):
                matched.append(s)
        return {"matched_signs": matched, "why": "rules on the profile: team size, open issues, stack, role"}
    if task == "report":
        booked = re.search(r"booked=(\d+)", user)
        target = re.search(r"target=(\d+)", user)
        b, t = int(booked.group(1)) if booked else 0, int(target.group(1)) if target else 1
        return {"report": f"{b} of {t} qualified calls booked.", "at_risk": b < t / 2, "plan": ["keep following up"]}
    if task == "status_update":
        return {"body": "A short update on your pilot: {status_line} I will write again when it moves."}
    return {}


def _sign_words(sign: str) -> list[str]:
    s = sign.lower()
    words = []
    for key in ("backlog", "python", "5 to 60", "spec", "30 open", "tracker", "unclear", "team lead"):
        if key in s:
            words.append({"5 to 60": "people", "30 open": "open tickets", "unclear": "unclear"}.get(key, key))
    return words or s.split()[:2]
