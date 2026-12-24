"""Start the operator agent's front door for Sim Hours:   python operator_agent.py

It connects OUT to Sim Hours over the relay (no public URL needed) and answers the operator contract's
five tools (describe, start_session, deliver, status, stop). Needs in .env:
  SIMHOURS_RELAY_KEY=swrelay.v1...      (shown once when you register the endpoint; never commit it)
  OPENROUTER_API_KEY=...                (the model; without it the offline rule model is used)
Records (secrets masked) go to data/; the run's traces go to traces/simhours/.
Stop with Ctrl+C; starting it again resumes the open session from data/.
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
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()
if os.getenv("OPAGENT_ABLATE"):
    sys.exit("OPAGENT_ABLATE is for evals only; unset it for a real run")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

from opagent.frontdoor.operator import FrontDoor  # noqa: E402
from opagent.frontdoor.relay import run_relay  # noqa: E402

if not os.getenv("SIMHOURS_RELAY_KEY"):
    sys.exit("Put SIMHOURS_RELAY_KEY=swrelay.v1... in the .env file first.")
door = FrontDoor()
print(f"Operator agent running (model: {door.model.name}). Stop with Ctrl+C.")
asyncio.run(run_relay(door.tools(), health_tool="describe"))
