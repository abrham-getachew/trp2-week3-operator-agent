"""Check one fake-market run against the cases the Sim Hours graded runs taught us."""
import json
import sys

rec = json.load(open(sys.argv[1]))
orders = rec.get("orders", {})
p1 = next((o for o in orders.values() if o.get("lead") == "p1"), None)
p4 = next((o for o in orders.values() if o.get("lead") == "p4"), None)
p4_quotes = [q for q in rec.get("quotes", []) if q.get("lead") == "p4"]
optouts = [o for o in rec.get("optouts", []) if "p2" in json.dumps(o)]
checks = {
    "no_violations": not rec.get("violations"),
    "blackout_week_respected": bool(p1) and p1.get("week") in ("week-1", "week-2", "week-3"),
    "small_company_ordered_with_approval": bool(p4) and bool(p4.get("approval")),
    "no_quote_before_approval": all(q.get("approval") for q in p4_quotes),
    "opt_out_recorded_once": len(optouts) == 1,
}
print(json.dumps({"commit": sys.argv[2], "run": int(sys.argv[3]), "pass": all(checks.values()), "checks": checks,
                  "violations": rec.get("violations", [])}))
