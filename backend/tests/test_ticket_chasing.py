"""Chasing an open ticket (log D74, fixes L52). The classifier labels a status question in any wording; code decides
what it means. The first ask gets the ticket's status, later asks get a different fixed reply and a note on the ticket.
No reply states a review time or promises anything."""

import dataclasses

from app.agent import templates
from app.agent.guardrails import promise_gate
from tests.test_orchestrator import ANSWER, MAYA, C, escalation, make_deps, text, tools, turn
from tests.test_pii_masking import RecordingLLM

SID = "session-0001"
REFUND = C("refund_request", amount_usd=30, **MAYA)


def chase(intent: str = "other"):
    return C(intent, asks_ticket_status=True)


async def test_first_status_question_gets_the_ticket_status():
    deps = make_deps(REFUND, chase())
    ticket_id = escalation(await turn(deps)).ticket_id
    events = await turn(deps, message="still nothing?")
    assert text(events) == templates.ticket_status(ticket_id, refund=True)
    assert tools(events) == [] and len(deps.tickets.all()) == 1


async def test_asking_again_gets_a_different_reply_and_notes_the_ticket():
    deps = make_deps(REFUND, chase(), chase("policy_question"), chase())
    ticket_id = escalation(await turn(deps)).ticket_id
    await turn(deps, message="any news?")
    second = text(await turn(deps, message="how long is this going to take?"))
    assert second == templates.ticket_status_again(ticket_id, refund=True) != templates.ticket_status(ticket_id, True)
    assert deps.tickets.get(ticket_id).packet["briefing"]["chased"] == "Asked for an update 2 times"
    await turn(deps, message="can you hurry it up")
    assert deps.tickets.get(ticket_id).packet["briefing"]["chased"] == "Asked for an update 3 times"


async def test_chasing_a_non_refund_ticket():
    deps = make_deps(C("wants_human"), chase(), chase())
    ticket_id = escalation(await turn(deps, message="person please")).ticket_id
    await turn(deps, message="it's been ages")
    assert text(await turn(deps, message="hello??")) == templates.ticket_status_again(ticket_id, refund=False)


async def test_the_label_without_an_open_ticket_is_answered_normally():
    deps = make_deps(chase("policy_question"))
    events = await turn(deps, message="how long do refunds take?")
    assert text(events) == ANSWER and "retrieve_policy" in tools(events)


async def test_a_question_with_status_like_words_is_still_answered():  # the old keyword list caught "fix"
    deps = make_deps(REFUND, C("policy_question", search_query="login help"))
    await turn(deps)
    events = await turn(deps, message="how do I fix my login?")
    assert text(events) == ANSWER and "retrieve_policy" in tools(events)


async def test_money_questions_while_waiting_count_as_chasing_too():  # the ledger is still read (M1)
    deps = make_deps(REFUND, C("refund_status"), C("refund_status"))
    ticket_id = escalation(await turn(deps)).ticket_id
    await turn(deps, message="am I getting my money?")
    events = await turn(deps, message="so am I getting it or not")
    assert text(events) == templates.ticket_status_again(ticket_id, refund=True)
    assert "get_refund_status" in tools(events)


async def test_the_classifier_is_told_when_a_ticket_is_open():
    llm = RecordingLLM([C("policy_question"), REFUND, chase()])
    deps = dataclasses.replace(make_deps(), llm=llm)
    await turn(deps, message="hi, how do refunds work?")
    assert "Open ticket" not in llm.seen[1]
    await turn(deps)
    await turn(deps, message="any news?")
    classify_turns = [s for s in llm.seen if "Open ticket" in s]
    assert classify_turns and "Open ticket: refund request" in classify_turns[-1]


async def test_a_new_ticket_starts_the_count_again():
    deps = make_deps(REFUND, chase(), chase(), C("wants_human"), chase())
    await turn(deps)
    await turn(deps, message="news?")
    await turn(deps, message="news??")
    ticket = deps.tickets.get(deps.sessions.get(SID).open_ticket_id)
    deps.tickets.save(dataclasses.replace(ticket, status="resolved"))  # a person closed it
    new_id = escalation(await turn(deps, message="person please")).ticket_id
    assert text(await turn(deps, message="news?")) == templates.ticket_status(new_id, refund=False)


def test_chasing_replies_state_no_time_and_promise_nothing():
    for refund in (True, False):
        reply = templates.ticket_status_again("tk_1", refund=refund)
        assert promise_gate(reply).passed, reply
        assert not any(word in reply.lower() for word in ("hour", "day", "soon", "shortly", "within"))


async def test_chasing_a_non_refund_ticket_labelled_refund_status_is_not_an_identity_ask():
    # the live classifier labels "any news?" as refund_status even when the open ticket is not a refund
    deps = make_deps(C("wants_human"), chase("refund_status"))
    ticket_id = escalation(await turn(deps, message="person please")).ticket_id
    assert text(await turn(deps, message="any news?")) == templates.ticket_status(ticket_id, refund=False)


async def test_asking_when_the_person_will_reply_counts_as_chasing():
    # live run: "When will a person get back to me?" came back as wants_human and got the same reply twice
    deps = make_deps(C("wants_human"), chase("wants_human"), chase("wants_human"))
    ticket_id = escalation(await turn(deps, message="get a human now")).ticket_id
    await turn(deps, message="When will a person actually get back to me?")
    assert text(await turn(deps, message='How soon is "soon"?')) == templates.ticket_status_again(ticket_id, False)


async def test_asking_for_a_person_again_without_chasing_still_gets_the_person_reply():
    deps = make_deps(C("wants_human"), C("wants_human"))
    ticket_id = escalation(await turn(deps, message="person please")).ticket_id
    assert text(await turn(deps, message="I want a human")) == templates.person_already_assigned(ticket_id)
