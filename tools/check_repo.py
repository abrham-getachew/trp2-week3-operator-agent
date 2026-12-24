"""Checks the repository before a submission:   python tools/check_repo.py

1. every registry entry passes its schema, and the five agents and two products load;
2. every file path named in the documents (in backticks) exists;
3. the submitted run's files are all there (traces, memory for each week, results);
4. every claim's evidence file contains its text (needs a local clone of the Week 2 repo: --w2 <path>, else skipped).
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from opagent.registry import Registry  # noqa: E402

DOCS = ["README.md", "OFFER.md", "RULES.md", "ARCHITECTURE.md", "CONTEXT.md", "FAILURES.md", "RESULTS.md",
        "AUTONOMY.md", "CLAIMS.md"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--w2", default=None)
    args = ap.parse_args()
    bad = 0
    reg = Registry.load()
    ok = not reg.rejected and set(reg.agents) == {"lead", "research", "outreach", "conversation", "pilot-delivery"} \
        and len(reg.products) >= 2
    print(f"[{'ok' if ok else 'FAIL'}] registries: agents {sorted(reg.agents)}, products {sorted(reg.products)}, rejected {reg.rejected}")
    bad += not ok
    for d in DOCS:
        p = ROOT / d
        if not p.exists():
            print(f"[FAIL] {d} missing")
            bad += 1
            continue
        for ref in sorted(set(re.findall(r"`([\w./<>*-]+\.(?:py|yaml|json|jsonl|md|txt))`", p.read_text(encoding="utf-8")))):
            if "<" in ref or "*" in ref:
                continue
            if not (ROOT / ref).exists() and not list(ROOT.glob(f"**/{ref}")):
                print(f"[FAIL] {d} names `{ref}`, which does not exist")
                bad += 1
    need = [ROOT / "traces" / "salesweek-submitted.jsonl", ROOT / "results" / "submitted" / "summary.json"] + \
        [ROOT / "memory" / f"week-{w}.json" for w in range(1, 5)]
    for n in need:
        if not n.exists():
            print(f"[FAIL] missing {n.relative_to(ROOT)}")
            bad += 1
    print(f"[{'ok' if all(n.exists() for n in need) else 'FAIL'}] submitted run files")
    if args.w2:
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "check_evidence.py"), "--repo", args.w2])
        bad += r.returncode != 0
    print("ALL CHECKS PASSED" if not bad else f"{bad} PROBLEM(S)")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
