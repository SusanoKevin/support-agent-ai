"""The handoff API a helpdesk, CRM or ITSM tool calls: token, one visitor's company, tickets, override and human
decisions (D40, D41).

Runs through HTTP with injected fakes, like test_api_chat. No Gemini, no database.
"""

from dataclasses import replace

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.tools.stores import DemoWorkspaces
from tests.test_api_chat import _parse_sse
from tests.test_orchestrator import DEV, MAYA, C, make_deps

WORKSPACE = "visitor-a1"
SID = "session-0001"
TOKEN = "test-handoff-token"


def desk(name: str = "Kim", workspace: str = WORKSPACE, token: str = TOKEN) -> dict[str, str]:
    """Headers the integrating tool sends: its token, which visitor's company, and who is acting."""
    return {"Authorization": f"Bearer {token}", "X-Workspace-Id": workspace, "X-Agent-Name": name}


AUTH = desk()


def _app(*script, workspaces: bool = True, token: str = TOKEN, demo_open: bool = False):
    deps = make_deps(*script)
    deps = replace(deps, settings=Settings(_env_file=None, handoff_api_token=token, handoff_demo_open=demo_open))
    if workspaces:
        deps = replace(deps, workspaces=DemoWorkspaces(deps.records.refunds))
    return create_app(deps=deps), deps


async def _call(app, method: str, path: str, **kwargs) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _chat(app, message: str = "refund $30", sid: str = SID, workspace: str = "visitor-a1") -> list:
    response = await _call(app, "POST", "/api/chat",
                           json={"session_id": sid, "workspace_id": workspace, "message": message})
    return _parse_sse(response.text)


def _ticket_id(events: list) -> str:
    return next(data["ticket_id"] for name, data in events if name == "escalation")


# --- who is calling -----------------------------------------------------------

@pytest.mark.parametrize("headers", [
    {"Authorization": f"Bearer {TOKEN}", "X-Agent-Name": "Kim"},
    {"Authorization": f"Bearer {TOKEN}", "X-Workspace-Id": "bad id!", "X-Agent-Name": "Kim"},
    {"Authorization": f"Bearer {TOKEN}", "X-Workspace-Id": WORKSPACE, "X-Agent-Name": " "},
    {"Authorization": f"Bearer {TOKEN}", "X-Workspace-Id": WORKSPACE, "X-Agent-Name": "K" * 61},
])
async def test_handoff_api_needs_a_workspace_and_a_name(headers):
    app, _ = _app()
    assert (await _call(app, "GET", "/api/agent/tickets", headers=headers)).status_code == 422


@pytest.mark.parametrize("token", ["wrong", "", TOKEN + "x", TOKEN.upper()])
async def test_a_wrong_or_missing_token_is_refused(token):
    app, _ = _app()
    headers = desk(token=token)
    assert (await _call(app, "GET", "/api/agent/tickets", headers=headers)).status_code == 401
    del headers["Authorization"]
    assert (await _call(app, "GET", "/api/agent/tickets", headers=headers)).status_code == 401


async def test_with_no_token_configured_the_api_is_off():
    app, _ = _app(token="")
    response = await _call(app, "GET", "/api/agent/tickets", headers=desk(token=""))
    assert response.status_code == 503


def _no_token(workspace: str = WORKSPACE) -> dict[str, str]:
    """What the public demo's support-team panel sends: no token, only the visitor's own workspace."""
    return {"X-Workspace-Id": workspace, "X-Agent-Name": "Demo visitor"}


async def test_demo_mode_lets_a_visitor_decide_their_own_tickets_without_the_token():
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA), token="", demo_open=True)
    ticket_id = _ticket_id(await _chat(app))
    listed = await _call(app, "GET", "/api/agent/tickets", headers=_no_token())
    assert [t["ticket_id"] for t in listed.json()["tickets"]] == [ticket_id]
    decided = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=_no_token(),
                          json={"decision": "approve", "amount_usd": 30, "note": "Refunded."})
    assert decided.status_code == 200


async def test_demo_mode_still_keeps_each_visitor_to_their_own_company():
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA), token="", demo_open=True)
    theirs = _ticket_id(await _chat(app, workspace="visitor-b1"))
    assert (await _call(app, "GET", "/api/agent/tickets", headers=_no_token())).json()["tickets"] == []
    decided = await _call(app, "POST", f"/api/agent/tickets/{theirs}/decision", headers=_no_token(),
                          json={"decision": "approve", "amount_usd": 30, "note": "n"})
    assert decided.status_code == 404


async def test_without_demo_mode_the_token_is_still_required():
    app, _ = _app()
    assert (await _call(app, "GET", "/api/agent/tickets", headers=_no_token())).status_code == 401


async def test_each_visitor_sees_only_their_own_company():  # closes L46
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA), C("refund_request", amount_usd=80, **MAYA))
    mine = _ticket_id(await _chat(app, workspace=WORKSPACE))
    theirs = _ticket_id(await _chat(app, "refund $80", sid="session-b001", workspace="visitor-b1"))
    listed = [t["ticket_id"] for t in (await _call(app, "GET", "/api/agent/tickets", headers=AUTH)).json()["tickets"]]
    assert mine in listed and theirs not in listed
    assert (await _call(app, "GET", "/api/agent/conversations/session-b001", headers=AUTH)).status_code == 404
    decided = await _call(app, "POST", f"/api/agent/tickets/{theirs}/decision", headers=AUTH,
                          json={"decision": "approve", "amount_usd": 80, "note": "n"})
    assert decided.status_code == 404


async def test_decisions_are_recorded_under_the_acting_person():
    app, deps = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    response = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=desk("Kim"),
                           json={"decision": "approve", "amount_usd": 30, "note": "Seat removed",
                                 "internal_note": "Within policy"})
    assert response.status_code == 200
    resolution = response.json()["resolution"]
    assert (resolution["reviewer"], resolution["internal_note"]) == ("Kim", "Within policy")


async def test_any_amount_up_to_what_is_left_on_the_charge_can_be_approved():
    # Approval limits per person belong to the integrating tool; the charge itself is still the ceiling here.
    app, _ = _app(C("refund_request", amount_usd=700, charge_ref="in_d1", **DEV))
    ticket_id = _ticket_id(await _chat(app, "refund $700 on in_d1"))
    body = {"decision": "approve", "amount_usd": 700, "note": "Unused seats"}
    assert (await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                        json=body)).status_code == 200


# --- tickets ----------------------------------------------------------------

async def test_ticket_list_shows_the_tickets_the_ai_filed_with_team_and_triage():
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA), C("wants_human"))
    await _chat(app, sid="session-a001")
    await _chat(app, "a person please", sid="session-a002")
    rows = (await _call(app, "GET", "/api/agent/tickets", headers=AUTH)).json()["tickets"]
    assert {r["team"] for r in rows} == {"billing", "general"}
    billing = next(r for r in rows if r["team"] == "billing")
    assert billing["packet"]["triage"]["verdict"] == "within_policy"
    assert billing["customer"]["email"] == "maya@example.com" and billing["session_id"] == "session-a001"


async def test_open_tickets_are_ordered_by_priority_then_oldest_first():
    app, _ = _app(C("wants_human"), C("billing_dispute", **DEV))
    await _chat(app, "a person please", sid="session-a001")
    await _chat(app, "charged twice", sid="session-a002")
    rows = (await _call(app, "GET", "/api/agent/tickets", headers=AUTH)).json()["tickets"]
    assert [r["priority"] for r in rows] == ["high", "normal"]


async def test_a_ticket_summary_shows_the_problem_not_the_last_line():  # P17
    app, _ = _app(C("other"), C("wants_human"))
    await _chat(app, "My billing page will not load and I am about to cancel.")
    ticket_id = _ticket_id(await _chat(app, "That did not help. Get me someone."))
    rows = (await _call(app, "GET", "/api/agent/tickets", headers=AUTH)).json()["tickets"]
    assert "billing page will not load" in next(r for r in rows if r["ticket_id"] == ticket_id)["summary"]


async def test_approving_a_refund_writes_it_and_tells_the_customer():
    app, deps = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    response = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                           json={"decision": "approve", "amount_usd": 30, "note": "Seat removed"})
    assert response.status_code == 200
    ws = deps.workspaces.stores_for("visitor-a1")
    ledger, tickets, outbox = ws.ledger, ws.tickets, ws.outbox
    [refund] = [r for r in ledger.refunds_for("u_1001") if r.refund_id == response.json()["refund"]["refund_id"]]
    assert (refund.amount_usd, refund.kind) == (30.0, "within_policy")
    assert tickets.get(ticket_id).status == "resolved"
    assert [n.kind for n in outbox.for_user("u_1001")] == ["request_filed", "refund_approved"]
    update = (await _call(app, "GET", f"/api/sessions/{SID}/updates?after=0")).json()
    [entry] = update["entries"]
    assert entry["role"] == "system" and "approved a refund of $30.00" in entry["text"] and "Kim" in entry["text"]
    assert update["mode"] == "bot"
    assert deps.sessions.get(SID).open_ticket_id is None


async def test_denying_a_refund_writes_nothing_and_shares_the_note():
    app, deps = _app(C("refund_request", amount_usd=80, **MAYA))
    ticket_id = _ticket_id(await _chat(app, "refund $80"))
    response = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                           json={"decision": "deny", "note": "Seats were used all month"})
    assert response.status_code == 200 and response.json()["refund"] is None
    ws = deps.workspaces.stores_for("visitor-a1")
    ledger, _, outbox = ws.ledger, ws.tickets, ws.outbox
    assert len(ledger.refunds_for("u_1001")) == len([r for r in deps.records.refunds if r.user_id == "u_1001"])
    assert outbox.for_user("u_1001")[-1].kind == "refund_denied"
    entries = (await _call(app, "GET", f"/api/sessions/{SID}/updates?after=0")).json()["entries"]
    assert "Seats were used all month" in entries[-1]["text"]


async def test_a_bad_decision_is_refused_with_its_reason():
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    over = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                       json={"decision": "approve", "amount_usd": 500, "note": "n"})
    assert over.status_code == 409 and over.json()["detail"]["reason"] == "over_remaining_amount"
    missing = await _call(app, "POST", "/api/agent/tickets/tk_missing/decision", headers=AUTH,
                          json={"decision": "deny", "note": "n"})
    assert missing.status_code == 404


async def test_resolving_a_non_refund_ticket_posts_an_update():
    app, _ = _app(C("wants_human"))
    ticket_id = _ticket_id(await _chat(app, "a person please"))
    response = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=AUTH,
                           json={"decision": "resolve", "note": "Called the customer back"})
    assert response.status_code == 200
    entries = (await _call(app, "GET", f"/api/sessions/{SID}/updates?after=0")).json()["entries"]
    assert "Called the customer back" in entries[-1]["text"]


# --- conversations and override ---------------------------------------------

async def test_conversation_shows_the_whole_chat_and_its_tickets():
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA))
    ticket_id = _ticket_id(await _chat(app))
    listing = (await _call(app, "GET", "/api/agent/conversations", headers=AUTH)).json()["conversations"]
    assert [c["session_id"] for c in listing] == [SID]
    detail = (await _call(app, "GET", f"/api/agent/conversations/{SID}", headers=AUTH)).json()
    assert [e["role"] for e in detail["entries"]] == ["customer", "assistant"]
    assert detail["account"]["email"] == "maya@example.com" and detail["mode"] == "awaiting_human"
    assert [t["ticket_id"] for t in detail["tickets"]] == [ticket_id]


async def test_takeover_silences_the_ai_until_handed_back():
    app, deps = _app(C("wants_human"), C("other"))
    await _chat(app, "a person please")
    taken = await _call(app, "POST", f"/api/agent/conversations/{SID}/takeover", headers=desk("Alex"),
                        json={})
    assert taken.status_code == 200
    sent = await _call(app, "POST", f"/api/agent/conversations/{SID}/messages", headers=desk("Alex"),
                       json={"text": "Hi, I'm Alex. How can I help?"})
    assert sent.status_code == 200

    silent = await _chat(app, "thanks Alex")
    assert [name for name, _ in silent] == ["done"]
    update = (await _call(app, "GET", f"/api/sessions/{SID}/updates?after=0")).json()
    assert update["mode"] == "human" and update["human_agent"] == "Alex"
    assert [(e["role"], e["author"]) for e in update["entries"]] == [("system", None), ("human_agent", "Alex")]
    assert all(e["role"] != "customer" for e in update["entries"])  # the widget already shows its own messages

    voice = await _call(app, "POST", "/api/voice/token", json={"session_id": SID})
    assert voice.status_code == 409

    released = await _call(app, "POST", f"/api/agent/conversations/{SID}/release", headers=desk("Alex"), json={})
    assert released.status_code == 200 and released.json()["mode"] == "awaiting_human"  # the ticket is still open
    back = await _chat(app, "hello again")
    assert any(name == "token" for name, _ in back)
    history = [role for role, _ in deps.sessions.get(SID).history]
    assert "human agent" in history


async def test_messages_need_a_takeover_first_and_an_existing_chat():
    app, _ = _app(C("other"))
    await _chat(app, "hi")
    early = await _call(app, "POST", f"/api/agent/conversations/{SID}/messages", headers=AUTH,
                        json={"text": "hello"})
    assert early.status_code == 409
    unknown = await _call(app, "POST", "/api/agent/conversations/session-none/takeover", headers=AUTH,
                          json={})
    assert unknown.status_code == 404


async def test_updates_only_return_entries_after_the_cursor():
    app, _ = _app(C("wants_human"))
    await _chat(app, "a person please")
    await _call(app, "POST", f"/api/agent/conversations/{SID}/takeover", headers=AUTH, json={})
    first = (await _call(app, "GET", f"/api/sessions/{SID}/updates?after=0")).json()["entries"]
    later = (await _call(app, "GET", f"/api/sessions/{SID}/updates?after={first[-1]['seq']}")).json()["entries"]
    assert len(first) == 1 and later == []
    unknown = (await _call(app, "GET", "/api/sessions/session-none/updates?after=0")).json()
    assert unknown == {"mode": "bot", "human_agent": None, "entries": []}


# --- the open demo cannot be flooded --------------------------------------------

async def test_reading_an_unknown_workspace_creates_nothing():
    app, deps = _app(demo_open=True)
    headers = desk(workspace="never-chatted")
    tickets = await _call(app, "GET", "/api/agent/tickets", headers=headers)
    settings = await _call(app, "GET", "/api/agent/settings", headers=headers)
    assert tickets.json() == {"tickets": []}
    assert settings.json() == {"ai_paused": False}
    assert deps.workspaces.find("never-chatted") is None


async def test_handoff_calls_are_capped_per_ip():
    app, _ = _app(demo_open=True)
    codes = [(await _call(app, "GET", "/api/agent/settings", headers=desk(workspace=f"visitor-{n:04}"))).status_code
             for n in range(121)]
    assert codes == [200] * 120 + [429]


def test_the_oldest_workspace_is_dropped_past_the_cap():
    workspaces = DemoWorkspaces((), limit=2)
    for workspace_id in ("visitor-1", "visitor-2", "visitor-3"):
        workspaces.stores_for(workspace_id)
    assert workspaces.find("visitor-1") is None
    assert workspaces.find("visitor-3") is not None


async def test_actions_from_an_unknown_workspace_find_nothing():
    app, deps = _app(C("refund_request", amount_usd=30, **MAYA), demo_open=True)
    ticket_id = _ticket_id(await _chat(app))
    stranger = desk(workspace="never-chatted")
    decided = await _call(app, "POST", f"/api/agent/tickets/{ticket_id}/decision", headers=stranger,
                          json={"decision": "approve", "amount_usd": 30, "note": "n"})
    taken = await _call(app, "POST", f"/api/agent/conversations/{SID}/takeover", headers=stranger, json={})
    assert (decided.status_code, taken.status_code) == (404, 404)
    assert deps.workspaces.find("never-chatted") is None


# --- a reloaded widget gets its chat back (log D96) ---------------------------

async def test_history_returns_this_sessions_chat_and_nothing_else():
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA), C("refund_request", amount_usd=30, **MAYA))
    await _chat(app)
    await _chat(app, sid="session-0002", workspace="visitor-b1")
    await _call(app, "POST", f"/api/agent/conversations/{SID}/takeover", headers=AUTH, json={})
    history = (await _call(app, "GET", f"/api/sessions/{SID}/history")).json()
    assert [e["role"] for e in history["entries"]] == ["customer", "assistant", "system"]
    assert history["entries"][0]["text"] == "refund $30"
    assert (history["mode"], history["human_agent"]) == ("human", "Kim")
    assert all("triage" not in e and "verdict" not in e for e in history["entries"])


async def test_history_of_an_unknown_session_is_empty():
    app, _ = _app()
    history = (await _call(app, "GET", "/api/sessions/session-none/history")).json()
    assert history == {"mode": "bot", "human_agent": None, "entries": []}


async def test_history_is_capped_per_ip():
    app, _ = _app()
    codes = [(await _call(app, "GET", f"/api/sessions/session-{n:04}/history")).status_code for n in range(31)]
    assert codes == [200] * 30 + [429]


async def test_history_hides_the_email_and_card_digits_the_customer_typed():
    """Log D96: the session id alone must not reveal the customer's email or card last 4."""
    app, _ = _app(C("refund_request", amount_usd=30, **MAYA))
    await _chat(app, message="refund $30 on in_m1 for 2026-11, maya@example.com, last 4 is 4242")
    entries = (await _call(app, "GET", f"/api/sessions/{SID}/history")).json()["entries"]
    text = " ".join(e["text"] for e in entries)
    assert "maya@example.com" not in text and "4242" not in text
    assert entries[0]["text"] == "refund $30 on in_m1 for 2026-11, m•••@example.com, last 4 is ••••"
