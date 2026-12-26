"""Run the sales week: four simulated weeks of the market, compressed, against the operator agent system.

    python run_week.py                       # real model (OPENROUTER_API_KEY in .env), the submitted run
    python run_week.py --offline             # no network: the offline rule model (for tests and evals)
    python run_week.py --offline --name t1   # another output folder

What it writes (for the submitted run, --name submitted):
  traces/<run>.jsonl          every step: trigger, agent, context sources and sizes, model and cost, action, tier, reason
  memory/week-1..4.json       memory as it stood at the end of each simulated week
  results/<name>/             the market's own records (sandbox outbox, owner queue, pipeline) and summary.json
The owner's decisions come from market/owner_script.yaml; the faults (a mail outage, duplicate events, a crash
mid-send, a kill switch) are in the same file.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))


def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def export(core, out: Path) -> None:
    """The system's own records of the run, as files RESULTS.md and CLAIMS.md point to."""
    from opagent import agents
    st = core.store
    effects = [{"key": r[0], "kind": r[1], "status": r[2], "created_ms": r[3], "done_ms": r[4], "agent": r[5]}
               for r in st.db.execute("SELECT key,kind,status,created_ms,done_ms,agent FROM effects ORDER BY created_ms")]
    approvals = [{"id": r[0], "kind": r[1], "status": r[2], "requested_ms": r[3], "decided_ms": r[4], "note": r[5],
                  "prospect": (json.loads(r[6]).get("action") or {}).get("prospect"),
                  "template": json.loads(r[6]).get("template"), "versions": json.loads(r[6]).get("versions")}
                 for r in st.db.execute("SELECT id,kind,status,requested_ms,decided_ms,decision_note,payload FROM approvals")]
    people = {pid: {"stage": agents.stage(core, pid), "product": agents.sysmem(core, pid, "product"),
                    "qualified": agents.sysmem(core, pid, "qualified"), "call_slot": agents.sysmem(core, pid, "call_slot"),
                    "order_id": agents.sysmem(core, pid, "order_id"), "order_states": agents.sysmem(core, pid, "order_states"),
                    "handoff": agents.sysmem(core, pid, "handoff"), "stage_history": agents.sysmem(core, pid, "stage_history")}
              for pid in st.get("name_index", {})}
    reports = {e["key"]: e["value"] for e in core.mem.entries("system", "reports")}
    forecasts = {e["key"]: e["value"] for e in core.mem.entries("system", "forecast")}
    files = {
        "claims_log.json": st.get("claims_log", []),
        "effects.json": effects,
        "approvals.json": approvals,
        "owner_notes.json": st.get("owner_notes", []),
        "people.json": people,
        "weekly_reports.json": reports,
        "forecasts.json": forecasts,
        "playbook.json": st.get("playbook", {}),
        "owner_edits.json": st.get("owner_edits", []),
        "template_overrides.json": st.get("template_overrides", {}),
        "registry_history.json": core.reg.history,
        "rules_in_force.json": core.reg.live_rules(),
    }
    for name, data in files.items():
        (out / name).write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="use the offline rule model (no network)")
    ap.add_argument("--name", default=None, help="output name (default: submitted, or offline)")
    ap.add_argument("--days", type=int, default=None)
    ap.add_argument("--no-crash", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--variant", default=None, choices=[None, "single"],
                    help="experiment: 'single' = every step sees the whole business, as one agent doing every job would")
    args = ap.parse_args()
    load_env()
    if os.getenv("OPAGENT_ABLATE"):
        sys.exit("OPAGENT_ABLATE is for evals only; unset it for a real run")
    try:
        import truststore
        truststore.inject_into_ssl()
    except Exception:
        pass
    from opagent import agents
    from opagent.core import Core, Crash, DAY_MS, HOUR_MS
    from opagent.llm import Model
    from opagent.market_sim import MarketSim, iso
    from opagent.registry import Registry

    provider = "offline" if args.offline else "openrouter"
    if provider == "openrouter" and not os.getenv("OPENROUTER_API_KEY"):
        sys.exit("OPENROUTER_API_KEY is not set (put it in .env), or run with --offline")
    name = args.name or ("submitted" if provider == "openrouter" else "offline")
    if args.variant and not args.name:
        name = f"variant-{args.variant}" + ("" if provider == "openrouter" else "-offline")
    out = ROOT / "results" / name
    work = ROOT / "work" / name
    for d in (out, work):
        if d.exists():
            shutil.rmtree(d)
    trace_dir = ROOT / "traces" if name == "submitted" else out / "traces"
    mem_dir = ROOT / "memory" if name == "submitted" else out / "memory"
    run_id = f"salesweek-{name}"
    if trace_dir.exists() and name == "submitted":
        for f in trace_dir.glob(f"{run_id}*.jsonl"):
            f.unlink()
    if mem_dir.exists() and name == "submitted":
        for f in mem_dir.glob("week-*.json"):
            f.unlink()

    reg = Registry.load()
    market = MarketSim(out / "market", reg.products)
    model = Model(provider=provider)
    script = market.script
    days = args.days or script["days"]

    def new_core():
        c = Core(work, Registry.load(), market, model, run_id, market.start_ms, trace_dir=trace_dir)
        c.store.put("snapshot_dir", str(mem_dir))
        c.whole_context = args.variant == "single"
        return c

    core = new_core()
    crash = script.get("faults", {}).get("crash")
    crashed = {"done": args.no_crash or not crash}

    def hook(key, fn):
        if crashed["done"] or fn != crash.get("on", "send_mail"):
            return False
        day = (market.now_ms - market.start_ms) // DAY_MS
        hour = ((market.now_ms - market.start_ms) % DAY_MS) // HOUR_MS + 8
        if day == crash["day"] and hour >= crash.get("after_hour", 10):
            crashed["done"] = True
            return True
        return False
    core.crash_hook = hook
    restarts = []

    def deliver(eid, kind, payload, at_ms):
        nonlocal core
        for attempt in range(3):
            try:
                return core.handle_now(eid, kind, payload, virtual_now_ms=at_ms)
            except Crash as e:
                restarts.append({"at": iso(market.now_ms), "event_id": eid, "why": str(e)})
                if not args.quiet:
                    print(f"  !! {e} -> restarting from the files on disk")
                core = new_core()
                core.crash_hook = hook
        raise RuntimeError("could not recover")

    ks = script.get("kill_switch") or {}
    stop_at = market.start_ms + ks["stop"]["day"] * DAY_MS + (ks["stop"]["hour"] - 8) * HOUR_MS if ks else None
    resume_at = market.start_ms + ks["resume"]["day"] * DAY_MS + (ks["resume"]["hour"] - 8) * HOUR_MS if ks else None
    t0 = time.time()
    t = market.start_ms
    end = market.start_ms + days * DAY_MS
    while t <= end:
        for due, kind, payload, eid in market.due_events(t):
            deliver(eid, kind, payload, max(due, core.now_ms))
        if stop_at and stop_at <= t < stop_at + HOUR_MS:
            r = core.stop("stop-owner-review", ks["stop"]["reason"])
            if not args.quiet:
                print(f"  {iso(t)} KILL SWITCH: {r}")
        if resume_at and resume_at <= t < resume_at + HOUR_MS and core.store.get("killed"):
            core.resume("owner")
            if not args.quiet:
                print(f"  {iso(t)} resumed by the owner")
        hour = ((t - market.start_ms) % DAY_MS) // HOUR_MS + 8
        if hour % 24 in script["tick_hours"]:
            deliver(f"tick-{iso(t)}", "tick", {}, t)
        if not args.quiet and (t - market.start_ms) % DAY_MS == 0:
            m = agents.measure(core)
            print(f"day {(t - market.start_ms) // DAY_MS:2d}  {iso(t)}  sent={len(market.outbox):3d}  "
                  f"calls={m['calls_booked']} qualified={m['qualified_calls']}  "
                  f"cost=${model.spent:.4f}  {time.time() - t0:.0f}s")
        t += HOUR_MS
    # the last week's report and memory snapshot
    week_done = core.store.get("weeks_reported", 0)
    trig = {"type": "week_end", "event_id": f"final-{iso(t)}"}
    for w in range(week_done + 1, days // 7 + 1):
        agents.week_end(core, w, trig)
    core.store.put("weeks_reported", days // 7)
    market.save()
    export(core, out)
    grade = market.grade(lambda pid: agents.stage(core, pid))
    summary = {
        "run_id": run_id, "system_version": __import__("opagent").SYSTEM_VERSION,
        "variant": args.variant or "specialists", "model": model.name, "provider": provider, "model_calls": model.calls,
        "model_cost_usd": round(model.spent, 6), "virtual_start": script["start"], "days": days,
        "measure": agents.measure(core), "pipeline": agents.pipeline_counts(core), "restarts": restarts,
        "versions_at_end": core.reg.versions(), "wall_seconds": round(time.time() - t0, 1),
        "market_grade": grade,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("measure", "pipeline", "model_calls", "model_cost_usd", "restarts")},
                     indent=1, default=str))
    errors = core.store.db.execute("SELECT event_id, note FROM inbox WHERE status='failed'").fetchall()
    summary["failed_events"] = [{"event_id": e[0], "note": e[1]} for e in errors]
    (out / "summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    print(f"end states ok: {grade['end_states_ok']}/{grade['people_total']}  violations: {len(grade['violations'])}  "
          f"failed events: {len(errors)}")
    for e in errors[:8]:
        print("  FAILED", e[0], (e[1] or "")[:300])
    for v in grade["violations"][:20]:
        print("  VIOLATION", v)
    print(f"results in {out}")


if __name__ == "__main__":
    main()
