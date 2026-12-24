"""Start the operator front door in PROBE mode (records what Sim Hours sends):  python probe.py

Needs SIMHOURS_RELAY_KEY in .env (the swrelay.v1... key Sim Hours shows ONCE when you register
an endpoint with contract "General operator front door" and transport "Relay").
"""
import asyncio
import logging
import os
import sys
from pathlib import Path

try:  # use the computer's certificate store (works behind company SSL inspection)
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))


def load_env(path: Path = ROOT / ".env") -> None:
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

from opagent.frontdoor.probe import TOOLS  # noqa: E402
from opagent.frontdoor.relay import run_relay  # noqa: E402

if not os.getenv("SIMHOURS_RELAY_KEY"):
    sys.exit("Put SIMHOURS_RELAY_KEY=swrelay.v1... in the .env file first.")
print("Probe running. In Sim Hours press 'Check health', then 'Check contract'. Stop with Ctrl+C.")
asyncio.run(run_relay(TOOLS, health_tool="describe"))
