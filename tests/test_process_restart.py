"""A real process restart: the agent's process is killed (os._exit, no cleanup) right after the mail service
accepted a message and before the agent recorded the answer. A new process resumes from the files on disk.
The message exists once, the open effect is finished with the same key, and the work after it runs once."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

CHILD = Path(__file__).with_name("process_child.py")


def run(work, phase, kill_at):
    return subprocess.run([sys.executable, str(CHILD), str(work), phase, str(kill_at)],
                          capture_output=True, text=True, timeout=300)


@pytest.mark.parametrize("kill_at", [1, 3])     # 1: sent on the owner's approval; 3: a follow-up sent alone
def test_killed_process_resumes_exactly_once(tmp_path, kill_at):
    a = run(tmp_path, "a", kill_at)
    assert a.returncode == 9, a.stderr                        # the process really died
    killed = json.loads((tmp_path / "killed_at.json").read_text())["key"]
    world = json.loads((tmp_path / "world.json").read_text())
    assert [m["key"] for m in world["sent"]].count(killed) == 1   # the service had accepted it
    db = sqlite3.connect(tmp_path / "state.db")
    assert db.execute("SELECT status FROM effects WHERE key=?", (killed,)).fetchone()[0] == "sending"
    db.close()

    b = run(tmp_path, "b", kill_at)
    assert b.returncode == 0, b.stderr
    world = json.loads((tmp_path / "world.json").read_text())
    keys = [m["key"] for m in world["sent"]]
    assert keys.count(killed) == 1 and len(keys) == len(set(keys))      # nothing sent twice
    db = sqlite3.connect(tmp_path / "state.db")
    assert db.execute("SELECT status FROM effects WHERE key=?", (killed,)).fetchone()[0] == "done"
    assert db.execute("SELECT COUNT(*) FROM effects WHERE status='sending'").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM inbox WHERE status='processing'").fetchone()[0] == 0
    db.close()
    trace = [json.loads(x) for x in (tmp_path / "traces" / "eval.jsonl").read_text().splitlines()]
    resume = [r for r in trace if (r.get("action") or {}).get("type") == "resume"]
    assert resume and killed in resume[0]["action"]["open_effects"]
    # the bookkeeping after each message ran once: the agent's record of messages it started matches the service
    db = sqlite3.connect(tmp_path / "state.db")
    row = db.execute("SELECT value FROM memory WHERE scope='system' AND key='initiated_ms' AND replaced_by IS NULL "
                     "ORDER BY id DESC LIMIT 1").fetchone()
    db.close()
    started = [k for k in keys if k.startswith("mail:p-1:out:")]
    assert row and len(json.loads(row[0])) == len(started) >= kill_at
