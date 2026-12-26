"""Run one eval case once on the offline model and keep its trace and memory, so a reader can see the
case happen step by step (the eval runner itself keeps only pass or fail).

    python evals/save_case_trace.py E-FORGET
writes evals/traces/<case>.jsonl and evals/traces/<case>-memory.json
"""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals"))
sys.path.insert(0, str(ROOT / "src"))
import run_evals as R  # noqa: E402
from opagent.llm import Model  # noqa: E402


def main(name):
    fn = R.CASES[name][0]
    ok, detail, c = fn(Model(provider="offline"))
    out = ROOT / "evals" / "traces"
    out.mkdir(parents=True, exist_ok=True)
    traces = sorted((c.dir / "traces").glob("*.jsonl"))
    with (out / f"{name}.jsonl").open("w", encoding="utf-8") as f:
        for t in traces:
            f.write(t.read_text(encoding="utf-8"))
    mem = {"case": name, "passed": ok, "detail": detail, "system_version": R.SYSTEM_VERSION,
           "prospect_entries_at_end": c.core.mem.entries("prospect", R.P1["id"]),
           "thread_at_end": c.core.mem.thread(R.P1["id"])}
    (out / f"{name}-memory.json").write_text(json.dumps(mem, indent=1, default=str), encoding="utf-8")
    shutil.rmtree(c.dir, ignore_errors=True)
    print(name, "passed" if ok else "FAILED", detail)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "E-FORGET"))
