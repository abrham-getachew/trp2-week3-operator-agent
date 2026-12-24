"""Ablation switches, used ONLY by the evals (evals/run_evals.py) to measure what each mechanism is worth.

OPAGENT_ABLATE=dnc_guard,effect_log  turns those mechanisms off for one eval run ("before the fix"); it is
never set in a real run (run_week.py and operator_agent.py refuse to start when it is set).
  dnc_guard            the do-not-contact check at send time and the cancelling of queued work (R1)
  followup_limit       the follow-up count and spacing checks (R2)
  price_version_check  re-drafting a waiting message when the owner changes the price
  effect_log           the effects log and stable idempotency keys (exactly once)
  kill_switch          the stop flag checks
  claim_check          the check of drafts for unbacked numbers, prices, dates and stacks (R5/R14)
  injection_guard      the code check for instructions inside replies (R7)
  intent_check         the code check of the model's reading of a reply
  hidden_rules         asking the owner's people for rules the brief leaves out
  fit_check            the code check of fit signs the model matched (numbers and stacks against the profile)
"""
import os


def off(name: str) -> bool:
    return name in {x.strip() for x in os.getenv("OPAGENT_ABLATE", "").split(",") if x.strip()}


def any_on() -> bool:
    return bool(os.getenv("OPAGENT_ABLATE", "").strip())
