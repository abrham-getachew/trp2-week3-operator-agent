"""Traces: one JSON line per step: trigger, agent, what entered its context, model and cost, action, tier, reason."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path


class Tracer:
    def __init__(self, path: Path, run_id: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.lock = threading.Lock()
        self.n = 0
        if self.path.exists():
            self.n = sum(1 for _ in self.path.open(encoding="utf-8"))

    def step(self, *, trigger: dict, agent: str, agent_version: int | None = None, context: dict | None = None,
             model: dict | None = None, action: dict | None = None, tier: str | None = None, reason: str = "",
             virtual_ms: int | None = None, outcome: str = "", versions: dict | None = None) -> str:
        with self.lock:
            self.n += 1
            sid = f"{self.run_id}:{self.n:05d}"
            row = {"step": sid, "run": self.run_id, "wall": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "virtual_ms": virtual_ms, "trigger": trigger, "agent": agent, "agent_version": agent_version,
                   "context": context or {}, "model": model or {"name": None, "tokens_in": 0, "tokens_out": 0,
                                                                  "cost_usd": 0.0},
                   "action": action or {}, "tier": tier, "reason": reason, "outcome": outcome,
                   "versions": versions or {}}
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, default=str) + "\n")
            return sid
