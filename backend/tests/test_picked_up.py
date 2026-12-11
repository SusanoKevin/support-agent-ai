"""A person picking up a ticket tells the customer (log D78). Zendesk sends a message when a ticket is assigned from
the queue; here the helpdesk calls the pick-up action, the customer sees who is looking at it, once, and the
"customer waiting" flag clears."""

from app.agent import templates
from tests.test_api_agent import AUTH, SID, WORKSPACE, _app, _call, _chat, _ticket_id, desk
from tests.test_orchestrator import MAYA, C


async def pick_up(app, ticket_id: str, headers=AUTH):
    return await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/pick-up", headers=headers)


async def updates(app) -> list[dict]:
    return (await _call(app, "GET", f"/api/sessions/{SID}/updates?after=0")).json()["entries"]


async def test_picking_up_tells_the_customer_who_is_looking():
    app, deps = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    response = await pick_up(app, ticket_id)
    assert response.status_code == 200 and response.json()["picked_up_by"] == "Kim"
    [entry] = await updates(app)
    assert entry["role"] == "system"
    assert entry["text"] == templates.picked_up("Kim", "billing", ticket_id)
    assert deps.workspaces.stores_for(WORKSPACE).tickets.get(ticket_id).picked_up_by == "Kim"


async def test_picking_up_twice_posts_once():
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    await pick_up(app, ticket_id)
    assert (await pick_up(app, ticket_id)).status_code == 200
    assert len(await updates(app)) == 1


async def test_someone_else_cannot_pick_up_a_ticket_already_picked_up():
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    await pick_up(app, ticket_id)
    response = await pick_up(app, ticket_id, headers=desk("Lee"))
    assert response.status_code == 409 and response.json()["detail"]["picked_up_by"] == "Kim"


async def test_a_closed_ticket_cannot_be_picked_up():
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                json={"decision": "approve", "amount_usd": 30, "note": "Approved."})
    assert (await pick_up(app, ticket_id)).status_code == 409


async def test_an_unknown_ticket_is_404():
    app, _ = _app()
    assert (await pick_up(app, "tk_0000000000")).status_code == 404


async def test_picking_up_clears_the_customer_waiting_flag():
    chase = C("other", asks_ticket_status=True)
    app, deps = _app(C("refund_request", amount_usd=30, **MAYA), chase, chase, chase)
    ticket_id = _ticket_id(await _chat(app))
    for _ in range(3):
        await _chat(app, "any news?")
    assert deps.sessions.get(SID).customer_waiting is True
    await pick_up(app, ticket_id)
    assert deps.sessions.get(SID).customer_waiting is False
    row = next(t for t in (await _call(app, "GET", "/api/agent/tickets", headers=AUTH)).json()["tickets"]
               if t["ticket_id"] == ticket_id)
    assert row["customer_waiting"] is False and row["picked_up_by"] == "Kim"


def test_the_picked_up_message_states_no_time_and_promises_nothing():
    from app.agent.guardrails import promise_gate
    text = templates.picked_up("Kim", "billing", "tk_1")
    assert promise_gate(text).passed and "Billing" in text
    assert not any(w in text.lower() for w in ("hour", "minute", "soon", "shortly", "within", "approve"))
