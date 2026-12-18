"""Hostile and racing inputs against the no-authority design and the handoff API (log D40 to D43).

Each test names the attack or race it rules out. No Gemini, no database.
"""

import asyncio
from dataclasses import replace

import httpx
import pytest

from app.agent import templates
from app.agent.guardrails import PROMISES
from tests.test_api_agent import AUTH, SID, TOKEN, _app, _call, _chat, _ticket_id
from tests.test_api_chat import _SlowLLM
from tests.test_orchestrator import DEV, LEE, MAYA, C, agent_refunds

REASONS = sorted(templates.ESCALATION_LEAD)


# --- the AI's own words never promise -----------------------------------------

@pytest.mark.parametrize("reason", REASONS)
def test_no_escalation_reply_promises_an_outcome(reason):
    for team in ("billing", "technical", "account_security", "general"):
        for existing in (False, True):
            text = templates.escalated(reason, "tk_1", team, existing)
            assert not PROMISES.search(text), (reason, team, text)


def test_no_fixed_reply_promises_an_outcome():
    fixed = [templates.refund_request_filed(30.0, "in_m1", "tk_1", existing) for existing in (False, True)]
    fixed += [templates.awaiting_human("tk_1"), templates.person_already_assigned("tk_1"), templates.GREETING, templates.OUT_OF_SCOPE, templates.TICKET_FAILED,
              templates.EMAIL_LOCKED, templates.HANDED_BACK, templates.human_joined("Kim"),
              *(templates.identity_locked(t, again) for t in ("tk_1", None) for again in (False, True)),
              *(templates.identity_not_verified(n) for n in (1, 2)), templates.ASK_LAST4, templates.ASK_EMAIL,
              templates.EMAIL_INVALID, templates.DIGITS_WRONG_LENGTH, templates.CARD_NUMBER_HIDDEN,
              templates.YOURE_WELCOME, templates.ANYTHING_ELSE, templates.REPEAT_NUDGE]
    assert [t for t in fixed if PROMISES.search(t)] == []


# --- races ---------------------------------------------------------------------

async def _post(client: httpx.AsyncClient, path: str, body: dict) -> httpx.Response:
    return await client.post(path, json=body, headers=AUTH)


async def test_double_clicked_approval_refunds_once():
    app, deps = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    body = {"decision": "approve", "amount_usd": 30, "note": "ok"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first, second = await asyncio.gather(*(_post(client, f"/api/agent/tickets/{ticket_id}/decision", body)
                                               for _ in range(2)))
    assert sorted([first.status_code, second.status_code]) == [200, 409]
    ws = deps.workspaces.stores_for("visitor-a1")
    ledger, _, _ = ws.ledger, ws.tickets, ws.outbox
    assert len([r for r in ledger.refunds_for("u_1001") if r.reason.startswith("Approved by Kim")]) == 1


async def test_decision_during_a_running_turn_keeps_both():
    app, deps = _app(C("refund_request", amount_usd=30, **MAYA), C("policy_question"))
    ticket_id = _ticket_id(await _chat(app))
    app.state.deps = replace(app.state.deps, llm=_SlowLLM(deps.llm))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await asyncio.gather(
            client.post("/api/chat", json={"session_id": SID, "workspace_id": "visitor-a1", "message": "seats?"}),
            _post(client, f"/api/agent/tickets/{ticket_id}/decision",
                  {"decision": "deny", "note": "used"}))
    state = deps.sessions.get(SID)
    history = [role for role, _ in state.history]
    assert history.count("customer") == 2 and "update" in history  # neither write was lost
    assert state.open_ticket_id is None and state.mode == "bot"


async def test_takeover_during_a_running_turn_silences_the_next_one():
    app, deps = _app(C("wants_human"), C("other"))
    await _chat(app, "a person please")
    app.state.deps = replace(app.state.deps, llm=_SlowLLM(deps.llm))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await asyncio.gather(
            client.post("/api/chat", json={"session_id": SID, "workspace_id": "visitor-a1", "message": "hello?"}),
            _post(client, f"/api/agent/conversations/{SID}/takeover", {}))
        after = await client.post("/api/chat", json={"session_id": SID, "workspace_id": "visitor-a1",
                                                     "message": "still there?"})
    assert deps.sessions.get(SID).mode == "human"
    assert "event: token" not in after.text


# --- console input --------------------------------------------------------------

@pytest.mark.parametrize("body", [
    {"decision": "approve", "amount_usd": 0, "note": "n"},
    {"decision": "approve", "amount_usd": -5, "note": "n"},
    {"decision": "deny", "note": ""},
    {"decision": "refund_everything", "note": "n"},
])
async def test_malformed_decisions_are_rejected(body):
    app, deps = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    assert (await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                        json=body)).status_code == 422
    assert agent_refunds(replace(deps, ledger=deps.workspaces.stores_for("visitor-a1").ledger)) == []


async def test_approving_without_an_amount_is_refused():
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    response = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                           json={"decision": "approve", "note": "n"})
    assert response.status_code == 409 and response.json()["detail"]["reason"] == "over_remaining_amount"


@pytest.mark.parametrize("path", ["/api/agent/tickets/..%2F..%2Fetc/decision", "/api/agent/conversations/bad id!"])
async def test_odd_ids_never_reach_the_stores(path):
    app, _ = _app()
    method = "POST" if path.endswith("decision") else "GET"
    response = await _call(app, method, path, headers=AUTH, json={"decision": "deny", "note": "n"})
    assert response.status_code in (404, 422)


async def test_token_and_workspace_in_the_query_string_are_ignored():
    app, _ = _app()
    response = await _call(app, "GET", f"/api/agent/tickets?x_workspace_id=visitor-a1&x_agent_name=Kim"
                                       f"&authorization=Bearer%20{TOKEN}")
    assert response.status_code == 422


async def test_human_message_is_stored_as_text_not_markup():
    app, deps = _app(C("wants_human"))
    await _chat(app, "a person please")
    await _call(app, "POST", f"/api/agent/conversations/{SID}/takeover", headers=AUTH, json={})
    payload = "<img src=x onerror=alert(1)>"
    await _call(app, "POST", f"/api/agent/conversations/{SID}/messages", headers=AUTH,
                json={"text": payload})
    entries = (await _call(app, "GET", f"/api/sessions/{SID}/updates?after=0")).json()["entries"]
    assert entries[-1]["text"] == payload  # the widget renders it as a text node, never as HTML


# --- customer side ----------------------------------------------------------------

@pytest.mark.parametrize("path", ["/api/sessions/bad%20id/updates", "/api/sessions/session-0001/updates?after=-1"])
async def test_bad_update_polls_are_rejected(path):
    app, _ = _app()
    assert (await _call(app, "GET", path)).status_code == 422


async def test_update_polling_is_rate_limited():
    app, _ = _app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        codes = [(await client.get(f"/api/sessions/{SID}/updates")).status_code for _ in range(91)]
    assert codes[:90] == [200] * 90 and codes[90] == 429


async def test_a_customer_cannot_read_another_chats_updates_without_its_id():
    app, _ = _app(C("wants_human"))
    await _chat(app, "a person please")
    await _call(app, "POST", f"/api/agent/conversations/{SID}/takeover", headers=AUTH, json={})
    other = (await _call(app, "GET", "/api/sessions/session-other1/updates?after=0")).json()
    assert other["entries"] == [] and other["mode"] == "bot"


# --- decisions on every kind of refund ticket --------------------------------------

async def test_a_duplicate_charge_ticket_can_be_approved_for_the_duplicate():
    app, deps = _app(C("billing_dispute", **DEV))
    ticket_id = _ticket_id(await _chat(app, "charged twice"))
    tickets = deps.workspaces.stores_for("visitor-a1").tickets
    assert tickets.get(ticket_id).team == "billing"
    response = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                           json={"decision": "approve", "amount_usd": 145, "note": "Duplicate"})
    assert response.status_code == 200
    assert response.json()["refund"]["charge_id"] == tickets.get(ticket_id).packet["charge_id"]


async def test_a_suspended_contract_ticket_can_only_be_resolved():
    # The AI stops before looking up charges (contract first), so the ticket names no charge (log L43).
    app, _ = _app(C("refund_request", amount_usd=20, **LEE))
    ticket_id = _ticket_id(await _chat(app, "refund $20"))
    approve = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                          json={"decision": "approve", "amount_usd": 20, "note": "Goodwill"})
    assert approve.status_code == 409 and approve.json()["detail"]["reason"] == "not_a_refund_ticket"
    resolve = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                          json={"decision": "resolve", "note": "Reactivated the contract"})
    assert resolve.status_code == 200


async def test_closing_a_refund_ticket_without_a_decision_writes_no_refund():
    app, deps = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    response = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                           json={"decision": "resolve", "note": "Customer withdrew it"})
    assert response.status_code == 200
    ledger = deps.workspaces.stores_for("visitor-a1").ledger
    assert len(ledger.refunds_for("u_1001")) == len([r for r in deps.records.refunds if r.user_id == "u_1001"])


def test_lockout_replies_do_not_promise_a_follow_up():
    """Log D94: the lockout reply said the team "will follow up by email" (D43)."""
    texts = [templates.EMAIL_LOCKED, *(templates.identity_locked(t, again) for t in ("tk_1", None) for again in (False, True))]
    assert [t for t in texts if "will follow up" in t] == []
