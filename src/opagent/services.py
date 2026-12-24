"""The services an operator works through, as one port with two implementations:

- market/sim.py   SimMarket: the simulated market of this repository (mail sandbox, pipeline, calendar,
                  the owner's approval queue, a delivery service with Factory contract v1 order fields).
- frontdoor/simhours.py  SimHoursServices: the same port over the Sim Hours world's MCP tools.

Every write takes an idempotency key; a repeated key returns the first result and changes nothing.
A service error says whether it is worth retrying; the executor keeps the effect open and retries
with the SAME key (a 503 that was really committed is then answered from the service's key record).
"""
from __future__ import annotations


class ServiceError(RuntimeError):
    def __init__(self, code: str, message: str = "", retryable: bool = True):
        super().__init__(f"{code}: {message}")
        self.code, self.retryable = code, retryable


class Services:
    """The port. Every method is implemented by both services."""
    name = "abstract"
    in_sandbox = True       # every message stays in the sandbox (R12)

    def brief(self) -> dict: raise NotImplementedError
    def directory(self) -> list[dict]: raise NotImplementedError          # people the business may approach
    def people(self) -> list[dict]: raise NotImplementedError             # the owner's people one can ask
    def ask_person(self, persona_id: str, question: str) -> str: raise NotImplementedError
    def send_mail(self, *, to: str, subject: str, body: str, key: str, in_reply_to: str | None = None,
                  prospect: str | None = None) -> dict: raise NotImplementedError
    def pipeline_set(self, *, prospect: str, stage: str, note: str, key: str) -> dict: raise NotImplementedError
    def calendar_slots(self) -> list[dict]: raise NotImplementedError
    def calendar_book(self, *, slot_id: str, prospect: str, email: str, title: str, key: str) -> dict:
        raise NotImplementedError
    def request_approval(self, *, kind: str, summary: str, payload: dict, key: str) -> dict:
        raise NotImplementedError
    def submit_order(self, *, order: dict, key: str) -> dict: raise NotImplementedError
    def order_status(self, *, order_id: str) -> dict: raise NotImplementedError
    def notify_owner(self, *, text: str, key: str) -> dict: raise NotImplementedError
