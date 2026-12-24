"""A fake market world door (MCP over streamable HTTP) with tool names unlike ours, to test the
Sim Hours adapter end to end on this machine: python tests/fake_world.py 8765"""
import json
import sys

from mcp.server.fastmcp import FastMCP

app = FastMCP("fake-market", host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
SENT, KEYS, STAGES, APPROVALS, ORDERS, BOOKED = [], {}, {}, {}, {}, []


def once(key, fn):
    if key in KEYS:
        return KEYS[key]
    KEYS[key] = fn()
    return KEYS[key]


@app.tool()
def view() -> dict:
    """The solver view: clock, the brief, the people you can ask."""
    return {"ok": True, "data": {"people": [{"id": "ops-lead", "name": "Rahel Mekonnen", "role": "Operations lead (owner's team)"}],
                                 "clock": "2027-02-01T08:00:00Z"}}


@app.tool()
def ask_person(persona_id: str, question: str) -> dict:
    """Ask a simulated person a question."""
    q = question.lower()
    if "never contact" in q or "companies" in q:
        return {"ok": True, "data": {"reply": "Never contact Copperline Freight; they are in a legal dispute with us."}}
    return {"ok": True, "data": {"reply": "Nothing else comes to mind."}}


@app.tool()
def crm_list_prospects() -> dict:
    """List the prospects in the pipeline record (people and their companies)."""
    return {"ok": True, "data": {"prospects": [
        {"id": "pr-1", "name": "Liya Tesfaye", "email": "liya@brightmill.test", "company": "Brightmill", "role": "CTO",
         "summary": "Brightmill: 20 people, Python web service, about 90 open issues."},
        {"id": "pr-2", "name": "Sam Okafor", "email": "sam@copperline.test", "company": "Copperline Freight", "role": "VP Engineering",
         "summary": "Copperline Freight: 30 people, Python (Django), about 60 open issues."}]}}


@app.tool()
def mail_send_message(recipient: str, subject: str, text: str, idempotency_key: str, reply_to_id: str = "") -> dict:
    """Send an email message to a person (sandbox)."""
    def do():
        SENT.append({"to": recipient, "subject": subject, "text": text, "reply_to": reply_to_id})
        return {"ok": True, "data": {"message_id": f"mm-{len(SENT)}"}}
    return once(idempotency_key, do)


@app.tool()
def crm_update_stage(prospect_id: str, stage: str, note: str, idempotency_key: str) -> dict:
    """Move a prospect to a stage of the pipeline record."""
    return once(idempotency_key, lambda: (STAGES.__setitem__(prospect_id, stage), {"ok": True, "data": {"stage": stage}})[1])


@app.tool()
def calendar_free_slots() -> dict:
    """List the owner's open call slots."""
    return {"ok": True, "data": {"slots": [{"slot_id": "s-1", "start": "2027-02-03T10:00:00Z"}]}}


@app.tool()
def calendar_book_call(slot_id: str, attendee: str, title: str, idempotency_key: str) -> dict:
    """Book a call in an open slot."""
    return once(idempotency_key, lambda: (BOOKED.append(slot_id), {"ok": True, "data": {"call_id": "c-1"}})[1])


@app.tool()
def approvals_request(kind: str, summary: str, idempotency_key: str) -> dict:
    """Put a request in the owner's approval queue."""
    return once(idempotency_key, lambda: (APPROVALS.__setitem__(f"a-{len(APPROVALS)+1}", summary),
                                          {"ok": True, "data": {"approval_id": f"a-{len(APPROVALS)}"}})[1])


@app.tool()
def delivery_submit_order(order_id: str, run_id: str, kind: str, client_name: str, request_text: str, idempotency_key: str) -> dict:
    """Place a pilot order with the delivery service (Factory contract v1 order fields)."""
    return once(idempotency_key, lambda: (ORDERS.__setitem__(order_id, client_name), {"ok": True, "data": {"accepted": True}})[1])


@app.tool()
def delivery_order_status(order_id: str) -> dict:
    """The status of a pilot order."""
    return {"ok": True, "data": {"state": "building"}}


@app.tool()
def debug_state() -> dict:
    """(test only) what the fake world recorded."""
    return {"sent": SENT, "stages": STAGES, "approvals": APPROVALS, "orders": ORDERS, "booked": BOOKED}


if __name__ == "__main__":
    app.run(transport="streamable-http")
