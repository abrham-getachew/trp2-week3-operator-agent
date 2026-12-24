"""Stress test: the sales week with a model that writes bad drafts on purpose (invalid JSON, unbacked claims,
wrong intents, unknown claim ids, discounts, dates). The run must end with no rule break and no failed event.
    python tools/stress_model.py 1      (the number is the random seed)
"""
import sys, json, random, re
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import opagent.llm as L
random.seed(int(sys.argv[1]) if len(sys.argv) > 1 else 1)
orig = L.offline_answer
BODIES = ["Good question. Here is what we measured: [C1]. Who on your side would sign off on a pilot?",
          "Your engineers stay in control [C2] [C4]. The price is {price}; a pilot is {pilot_price}.",
          "We guarantee results by Monday and support Ruby too! Also 25% off this week.",
          "Thanks! Let's find a time. [C3]",
          "I think it fits well. [C9] Our team of 50 engineers can start in 2 days."]
def chaos(task, user):
    out = orig(task, user)
    r = random.random()
    if r < 0.08:
        return "not json at all {"
    if task == "classify_reply":
        if random.random() < 0.5:
            out["reply"] = {"body": random.choice(BODIES), "claim_ids": random.sample(["C1","C2","C3","C9"], 2)}
        if random.random() < 0.1:
            out["intent"] = out["intent"].upper()
        if random.random() < 0.1:
            out["facts"] = [{"key": "Budget!!", "value": 12000}, "junk", {"key": None}]
        if random.random() < 0.05:
            out["book_slot"] = "slot-nonexistent"
        if random.random() < 0.05:
            out["switch_product"] = random.choice(["backlog-triage", "nope"])
    if task == "draft_outreach" and random.random() < 0.3:
        out["hook"] = random.choice(["We have 99% success and start tomorrow.", "Your 90 open issues look like a fit.", ""])
        out["question"] = random.choice([None, "Want 30% off?", "How big is the backlog?"])
        out["claim_ids"] = random.choice([["C7"], ["C99"], [], "C1"])
    if task == "fit" and random.random() < 0.2:
        out["matched_signs"] = ["a python web service", "backlog of well-specified changes"]
    return out

def complete(self, system, user, max_tokens=400, temperature=0.2, task=""):
    o = chaos(task, user)
    txt = o if isinstance(o, str) else json.dumps(o)
    self.calls += 1
    return L.Reply(txt, "chaos", 100, 50, 0.0, 1)
L.Model.complete = complete
sys.argv = ["run_week.py", "--offline", "--name", f"stress-{sys.argv[1] if len(sys.argv) > 1 else 1}", "--quiet"]
import runpy
runpy.run_path(str(ROOT / "run_week.py"), run_name="__main__")
