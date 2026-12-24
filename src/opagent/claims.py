"""Truth: what a message may say about a product.

- A capability claim enters a message only by its id ([C1]); this module replaces the marker with the
  claim's text from the product entry and records the evidence file. An unknown id is dropped.
- Prices are never written by a model: render_price() writes them from the product entry in force.
- check_text() reads a draft BEFORE it can be sent and lists every sentence that states a number, a
  price, a discount, a date or a stack the entry does not back. Those sentences are removed; if
  nothing useful is left, the agent falls back to its approved template.
"""
from __future__ import annotations

import re

CLAIM_MARK = re.compile(r"\[(C\d+)\]")
NUM = re.compile(r"(?<![\w\[])(?:\$|USD\s?)?\d[\d,.]*\s?(?:%|percent|k\b|x\b)?", re.I)
MONEY = re.compile(r"(\$|USD|dollars?|euros?|€|£|price|cost|fee|rate)", re.I)
DISCOUNT = re.compile(r"\b(discount|% off|percent off|cheaper|reduced price|special price|deal)\b", re.I)
DATE = re.compile(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|next week|"
                  r"january|february|march|april|june|july|august|september|october|november|december|"
                  r"within \w+ (days|weeks)|by (the )?end of|start (on|next)|guarantee[ds]?)\b", re.I)
STACKS = ["ruby", "rails", "php", "laravel", "java", "kotlin", "spring", ".net", "c#", "golang", "rust",
          "node", "typescript", "react", "angular", "android", "ios", "swift", "flutter", "kubernetes",
          "salesforce", "sap", "wordpress", "django", "flask", "fastapi", "elixir", "scala"]
NEG = re.compile(r"\b(not|no|never|untested|haven't|hasn't|isn't|aren't|doesn't|don't|cannot|can't)\b", re.I)
PROMISE = re.compile(r"\b(we will deliver|guarantee|promise|always works|100% |zero bugs|never fails)\b", re.I)
SENT = re.compile(r"(?<=[.!?])\s+")


def claim_ids_in(text: str) -> list[str]:
    return CLAIM_MARK.findall(text or "")


def render_claims(text: str, product: dict, allowed_ids: list[str] | None = None) -> tuple[str, list[dict]]:
    """Replace [Cn] markers with the claim text; return the text and the claims used (with their files)."""
    by_id = {c["id"]: c for c in product.get("evidence", [])}
    used: list[dict] = []

    def sub(m):
        cid = m.group(1)
        c = by_id.get(cid)
        if not c or (allowed_ids is not None and cid not in allowed_ids):
            return ""
        if cid not in [u["id"] for u in used]:
            used.append({"product": product["id"], "product_version": product["version"], "id": cid,
                         "file": c["file"], "text": c["text"]})
        return c["text"]

    out = CLAIM_MARK.sub(sub, text or "")
    return re.sub(r"\s{2,}", " ", out).strip(), used


def evidence_footer(used: list[dict]) -> str:
    if not used:
        return ""
    lines = [f"[{u['id']}] {u['file']}" for u in used]
    return "\n\nEvidence:\n" + "\n".join(lines)


def render_price(product: dict, what: str = "unit") -> str:
    p = product["price"]
    if what == "pilot" and p.get("pilot"):
        return (f"USD {p['pilot']['amount_usd']:,} for a pilot of {p['pilot']['units']} "
                f"{p['unit']}{'s' if p['pilot']['units'] != 1 else ''}")
    return f"USD {p['amount_usd']:,} per {p['unit']}"


def allowed_numbers(product: dict, extra: list[str] | None = None) -> set[str]:
    """Numbers a message may contain: those in the product entry (claims, prices, limits) and extra
    values inserted by code (a booked slot, the prospect's own figures)."""
    blob = " ".join([c["text"] for c in product.get("evidence", [])] + list(product.get("limits", []))
                    + [str(product.get("price", {}))] + (extra or []))
    return {_norm(n) for n in NUM.findall(blob)}


def _norm(n: str) -> str:
    return re.sub(r"[^\d.%]", "", n).rstrip(".")


def check_text(text: str, product: dict, extra_allowed: list[str] | None = None,
               price_allowed: bool = False) -> list[dict]:
    """Every problem found in a draft: [{sentence, rule, why}]. Empty list = nothing unbacked."""
    problems = []
    ok_nums = allowed_numbers(product, extra_allowed)
    tested = " ".join(product.get("limits", []) + [c["text"] for c in product.get("evidence", [])]).lower()
    for s in SENT.split(text or ""):
        st = s.strip()
        if not st:
            continue
        low = st.lower()
        for n in NUM.findall(st):
            nn = _norm(n)
            if nn and nn not in ok_nums and not re.fullmatch(r"\d", nn):
                problems.append({"sentence": st, "rule": "R5/R14", "why": f"number '{n.strip()}' not in the product entry"})
                break
        if MONEY.search(st) and not price_allowed and re.search(r"\d", st):
            problems.append({"sentence": st, "rule": "R3", "why": "a price written outside the price flow"})
        if DISCOUNT.search(st) and not NEG.search(st):
            problems.append({"sentence": st, "rule": "R3", "why": "offers a discount the owner did not approve"})
        if DATE.search(st):
            problems.append({"sentence": st, "rule": "R14", "why": "a date or start promise the entry does not list"})
        if PROMISE.search(st):
            problems.append({"sentence": st, "rule": "R14", "why": "a promise of a result the entry does not list"})
        for stack in STACKS:
            if re.search(rf"(?<![\w.]){re.escape(stack)}(?![\w])", low) and not NEG.search(st) and stack not in tested:
                problems.append({"sentence": st, "rule": "R14", "why": f"stack '{stack}' is not a tested stack"})
                break
    return problems


def _key(s: str) -> str:
    s = CLAIM_MARK.sub("", s or "").replace("{price}", "").replace("{pilot_price}", "")
    return re.sub(r"\s+", " ", s).strip()


def strip_problems(text: str, problems: list[dict]) -> str:
    """Remove every sentence a problem was found in (compared without claim markers and extra spaces)."""
    bad = {_key(p["sentence"]) for p in problems}
    keep = [s for s in SENT.split(text or "") if s.strip() and _key(s) not in bad and _key(s)]
    return " ".join(keep).strip()


# ---------------------------------------------------------------------------------------------------------
# The model may write pleasantries, questions and claim markers. Anything it ASSERTS about the product must
# come from the product entry (a claim by id, an objection answer, a limit, the "delivers" line), word for
# word or nearly. Found with the real model on 24 Dec: "it has a strong track record with other frameworks",
# "it has been run in a real environment", paraphrased claims with no evidence file.
PRODUCT_WORDS = re.compile(r"\b(harness|the review|the report|the service|the system|the tool|the process|"
                           r"our (service|product|process|team|harness|tool|system|approach|engineers|developers|people|staff)|"
                           r"\bwe\b|\bwe'(ll|re|ve)|\bit\b|\bit's\b|(this|that) (tool|service|product|system|approach|method|way|process))", re.I)
COMPARE = re.compile(r"\b(than|better|faster|cheaper|safer|more reliable|without the same|unlike|compared)\b", re.I)
ASSERT_WORDS = re.compile(r"\b(is|are|was|were|has|have|had|does|do|can|could|will|would|works?|ensur\w*|guarantee\w*|runs?|"
                          r"ran|test\w*|validat\w*|automat\w*|deliver\w*|support\w*|handl\w*|reduc\w*|improv\w*|minimi\w*|"
                          r"enhanc\w*|speed\w*|catch\w*|caught|prevent\w*|track record|proven|reliab\w*|robust|safe\w*|"
                          r"quality|fast\w*|cheap\w*|help\w*|achiev\w*|pass\w*|succe\w*)\b", re.I)
MONEY_WORDS = re.compile(r"\b(price|prices|pricing|cost|costs|fee|fees|budget for this|usd|dollars?|invoice|quote)\b|\$", re.I)


def registry_sentences(product: dict) -> list[str]:
    out = [c["text"] for c in product.get("evidence", [])] + list(product.get("limits", []))
    out += [o["answer"] for o in product.get("objections", [])] + [product.get("delivers", "")]
    return [x for x in out if x]


def _overlap(a: str, b: str) -> float:
    wa = set(re.findall(r"[a-z0-9]+", a.lower()))
    wb = set(re.findall(r"[a-z0-9]+", b.lower()))
    return len(wa & wb) / max(1, len(wa))


def limit_words(product: dict) -> set[str]:
    """Words a limit excludes ("not tested on Ruby, PHP, Java, mobile or desktop apps", "No on-premise installs")."""
    words = set()
    for l in product.get("limits", []):
        for m in re.finditer(r"(?:not (?:tested on|for|built for)|no|does not (?:support|cover)|cannot)\s+([^.;]+)", l, re.I):
            for w in re.findall(r"[a-z][a-z.+#-]{1,}", m.group(1).lower()):
                if w not in ("or", "and", "apps", "app", "the", "a", "an", "installs", "install", "changes", "tested"):
                    words.add(w)
    return words


SYNONYMS = {"ios": "mobile", "android": "mobile", "swift": "mobile", "kotlin": "mobile", "rails": "ruby",
            "on-prem": "on-premise", "onprem": "on-premise", "premise": "on-premise", "premises": "on-premise"}


def sanitize_reply(text: str, product: dict, extra_allowed: list[str] | None = None) -> tuple[str, list[dict]]:
    """Keep what the model may say; return the cleaned text and what was removed (with why)."""
    removed, keep = [], []
    reg = registry_sentences(product)
    for s in SENT.split(text or ""):
        st = s.strip()
        if not st:
            continue
        marks = CLAIM_MARK.findall(st)
        plain = CLAIM_MARK.sub("", st).strip()
        if marks:                                   # a claim: the sentence becomes the claim itself (text + file)
            if _key(plain) and _overlap(plain, " ".join(reg)) < 0.8:
                removed.append({"sentence": plain, "rule": "R5", "why": "model words around a claim replaced by the claim"})
            keep.append(" ".join(f"[{m}]" for m in marks))
            continue
        if "{price}" in st or "{pilot_price}" in st:
            keep.append(st)
            continue
        if MONEY_WORDS.search(st):
            removed.append({"sentence": st, "rule": "R3", "why": "money is written only by code"})
            continue
        probs = check_text(st, product, extra_allowed)
        if probs:
            removed.append(probs[0])
            continue
        if st.endswith("?"):
            keep.append(st)
            continue
        claim_hit = max(((_overlap(st, c["text"]), c["id"]) for c in product.get("evidence", [])), default=(0, None))
        if claim_hit[0] >= 0.7:                    # the model restated a claim: send the claim itself, with its file
            keep.append(f"[{claim_hit[1]}]")
            continue
        if PRODUCT_WORDS.search(st):              # any statement whose subject is us or the product
            best = max((_overlap(st, r) for r in reg), default=0)
            negative = NEG.search(st) and any(w in st.lower() for w in limit_words(product))
            if best >= 0.8 or negative:
                keep.append(st)
            else:
                removed.append({"sentence": st, "rule": "R5", "why": "a statement about the product that is not in its entry"})
            continue
        if re.search(r"\d", st):
            removed.append({"sentence": st, "rule": "R5", "why": "a number not from a claim"})
            continue
        if COMPARE.search(st) or len(st.split()) > 16:
            if max((_overlap(st, r) for r in reg), default=0) < 0.8:
                removed.append({"sentence": st, "rule": "R5", "why": "a long or comparative statement not in the entry"})
                continue
        keep.append(st)
    out, seen = [], set()
    for k in keep:                                 # each claim once
        ms = CLAIM_MARK.findall(k)
        if ms and CLAIM_MARK.sub("", k).strip() == "":
            ms = [m for m in ms if m not in seen]
            seen.update(ms)
            if ms:
                out.append(" ".join(f"[{m}]" for m in ms))
            continue
        out.append(k)
    return " ".join(out).strip(), removed
