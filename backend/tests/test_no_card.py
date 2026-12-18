"""A customer who does not pay by card cannot pass the identity check, so a person takes over (U6). The model only
labels the message; code decides what happens (D40)."""

from app.agent import templates
from app.tools.actions import ticket_team
from tests.test_orchestrator import C, escalation, make_deps, text, tools, turn


def test_identity_ask_offers_a_way_forward():
    assert "If you don't pay by card, just say so" in templates.ASK_IDENTITY
    assert "ask about our refund rules without sharing these" in templates.ASK_IDENTITY


async def test_no_card_while_identity_is_pending_files_a_billing_ticket_without_checking():
    deps = make_deps(C("refund_request"), C("other", no_card=True))
    await turn(deps, message="I want a refund")
    events = await turn(deps, message="I pay by invoice")
    assert escalation(events).reason == "no_card_identity"
    assert "verify_account" not in tools(events)
    ticket = deps.tickets.all()[0]
    assert ticket.team == "billing" and len(deps.tickets.all()) == 1
    assert text(events).startswith("Thanks for telling me.")
    state = deps.sessions.get("session-0001")
    assert state.pending is None and state.open_ticket_intent == "refund_request"


async def test_no_card_with_nothing_pending_is_answered_normally():
    deps = make_deps(C("policy_question", no_card=True))
    events = await turn(deps, message="I pay by PayPal, how do refunds work?")
    assert escalation(events) is None and deps.tickets.all() == ()


async def test_a_security_message_still_goes_to_security():
    deps = make_deps(C("refund_request"), C("security_or_legal", no_card=True))
    await turn(deps, message="I want a refund")
    events = await turn(deps, message="I never had a card here, my account was hacked")
    assert escalation(events).reason == "security_or_legal"


def test_no_card_tickets_go_to_billing():
    assert ticket_team("no_card_identity") == "billing"
