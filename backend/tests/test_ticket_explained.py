"""Asking what a ticket is while one is open (log D87, fixes L54). The classifier often labels the question with
the open ticket's own intent, so the same-issue rule (D60) used to answer "This is already with our team". A fixed
reply now explains what a ticket is and what its number is for, whatever the label."""

import pytest

from app.agent import templates
from app.agent.guardrails import promise_gate
from tests.test_orchestrator import ANSWER, MAYA, C, escalation, make_deps, text, tools, turn

REFUND = C("refund_request", amount_usd=30, **MAYA)


@pytest.mark.parametrize("label", ["refund_request", "policy_question", "other", "refund_status"])
@pytest.mark.parametrize("message", ["what is a ticket number?", "What's a ticket?",
                                     "what does the ticket number do", "what is the ticket number for?",
                                     "sorry, what does ticket mean"])
async def test_what_is_a_ticket_gets_an_explanation_with_the_number(label, message):
    deps = make_deps(REFUND, C(label))
    ticket_id = escalation(await turn(deps)).ticket_id
    events = await turn(deps, message=message)
    reply = text(events)
    assert reply == templates.ticket_explained(ticket_id)
    assert ticket_id in reply and "reference" in reply and "person" in reply
    assert tools(events) == [] and len(deps.tickets.all()) == 1


def test_the_explanation_promises_nothing():
    assert promise_gate(templates.ticket_explained("tk_1")).passed


async def test_without_an_open_ticket_the_glossary_answers():
    deps = make_deps(C("policy_question", search_query="ticket number"))
    events = await turn(deps, message="what is a ticket number?")
    assert text(events) == ANSWER and "retrieve_policy" in tools(events)


@pytest.mark.parametrize("message", ["what's happening with my ticket?", "what is taking so long with the ticket"])
async def test_a_status_question_about_the_ticket_is_not_a_definition(message):
    deps = make_deps(REFUND, C("other", asks_ticket_status=True))
    ticket_id = escalation(await turn(deps)).ticket_id
    assert text(await turn(deps, message=message)) == templates.ticket_status(ticket_id, refund=True)
