"""Checks every capability claim in the product registry: its evidence file exists at the pinned commit and
contains the text the entry says it contains.

    python tools/check_evidence.py                         # fetches each file from GitHub (raw)
    python tools/check_evidence.py --repo ../trp2-week2-delivery-harness   # or reads a local clone at that commit
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from opagent.registry import Registry  # noqa: E402

GH = re.compile(r"https://github\.com/([^/]+)/([^/]+)/blob/([0-9a-f]{40})/(.+)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=None)
    args = ap.parse_args()
    ok = True
    for pid, p in Registry.load().products.items():
        for c in p["evidence"]:
            m = GH.match(c["file"])
            if not m:
                print(f"{pid} {c['id']}: not a pinned GitHub file: {c['file']}")
                ok = False
                continue
            owner, repo, sha, path = m.groups()
            if args.repo:
                try:
                    text = subprocess.run(["git", "-C", args.repo, "show", f"{sha}:{path}"], capture_output=True,
                                          text=True, check=True).stdout
                except subprocess.CalledProcessError as e:
                    print(f"{pid} {c['id']}: {path} not found at {sha[:7]}: {e.stderr.strip()[:120]}")
                    ok = False
                    continue
            else:
                import httpx
                try:
                    import truststore
                    truststore.inject_into_ssl()
                except Exception:
                    pass
                r = httpx.get(f"https://raw.githubusercontent.com/{owner}/{repo}/{sha}/{path}", timeout=30)
                if r.status_code != 200:
                    print(f"{pid} {c['id']}: HTTP {r.status_code} for {path}")
                    ok = False
                    continue
                text = r.text
            found = c["contains"] in text
            ok &= found
            print(f"{pid} {c['id']}: {'OK ' if found else 'MISSING'} '{c['contains']}' in {path} @ {sha[:7]}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
