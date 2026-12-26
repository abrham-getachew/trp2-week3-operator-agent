"""One phase of the real process restart test (tests/test_process_restart.py).

    python tests/process_child.py <workdir> a   # runs until the mail service accepts the first message,
                                               # then the process dies at once (os._exit), before the agent
                                               # records the answer: the service accepted the write, the
                                               # response was lost
    python tests/process_child.py <workdir> b   # a new process: resumes from the files on disk and goes on
    a third argument N kills at the N-th message instead of the first (1: the first message, sent when the
    owner approves its template; 3: the second follow-up, which the agent sends alone on a tick)

The mail service is file-backed and idempotent by key, like a real service with idempotency keys: its state
(world.json) is written before it answers. The agent's state is its SQLite checkpoint in <workdir>.
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals"))
sys.path.insert(0, str(ROOT / "src"))
import run_evals as R  # noqa: E402
from opagent.llm import Model  # noqa: E402

FIELDS = ("sent", "keys", "stages", "approvals", "orders", "booked", "notes", "asked", "now")


class FileWorld(R.EvalWorld):
    """The eval world, with its state on disk: what a service accepted survives the client's death."""

    def __init__(self, people, path: Path):
        super().__init__(people)
        self.path = path
        if path.exists():
            for k, v in json.loads(path.read_text(encoding="utf-8")).items():
                setattr(self, k, v)

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: getattr(self, k) for k in FIELDS}, default=str), encoding="utf-8")
        os.replace(tmp, self.path)

    def _once(self, key, fn):
        out = super()._once(key, fn)
        self.save()                         # durable before the answer goes back
        return out


def schedule(c) -> None:
    """Day 0 the first message waits for the template's approval; the owner approves at once; the first
    follow-up template is approved on day 5; the second follow-up goes out alone."""
    c.days(0, 1)
    R.approve_templates(c, R.START + 5 * R.HOUR)
    c.days(1, 5)
    R.approve_templates(c, R.START + 5 * R.DAY)
    c.days(5, 14)


def main(workdir: str, phase: str, kill_at: int = 1) -> None:
    work = Path(workdir)
    c = R.Ctx([R.P1], Model(provider="offline"))
    R.shutil.rmtree(c.dir, ignore_errors=True)
    c.dir = work
    c.world = FileWorld([R.P1], work / "world.json")
    c.core = c.new_core()
    log = {"phase": phase, "pid": os.getpid()}
    if phase == "a":
        seen = {"n": 0}

        def die(key, fn):
            if fn == "send_mail":
                seen["n"] += 1
            if fn == "send_mail" and seen["n"] == kill_at:
                (work / "killed_at.json").write_text(json.dumps({"key": key, "pid": os.getpid()}), encoding="utf-8")
                os._exit(9)                 # no cleanup, no exception handlers: the process is gone
            return False
        c.core.crash_hook = die
        c.days(0, 1)
        schedule(c)
        log["note"] = "phase a ended without reaching the message to kill at"
    else:
        schedule(c)                         # the same events again: the ones already handled return their first answer
        c.days(14, 16)
        c.world.save()
    (work / f"phase-{phase}.json").write_text(json.dumps(log), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 1)
