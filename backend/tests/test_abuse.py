"""Abuse is not frustration (log D82, P33). Threats, slurs or name-calling aimed at the assistant or staff get one
calm boundary line; a second time the AI ends its part of the chat with a fixed line, the ticket is tagged so the
team decides whether to reply, and the AI stays silent until a person hands the chat back. Swearing about the
problem stays `frustrated`. No ban and no account action. Salesforce, Chatbot.com and call centres do the same."""

from app.agent import console, templates
from app.agent.guardrails import promise_gate, tone_gate
from app.agent.llm import CLASSIFY_SYSTEM
from tests.test_orchestrator import C, escalation, make_deps, text, turn

SID = "session-0001"


async def test_first_abusive_message_gets_a_calm_boundary_and_no_ticket():
    deps = make_deps(C("other", abusive=True, frustrated=True))
    events = await turn(deps, message="you worthless piece of garbage, answer me")
    assert templates.ABUSE_BOUNDARY in text(events)
    assert escalation(events) is None and not deps.tickets.all()
    assert not deps.sessions.get(SID).ai_stopped


async def test_second_abusive_message_ends_the_ai_and_tags_a_ticket_for_the_team():
    deps = make_deps(C("other", abusive=True), C("other", abusive=True))
    await turn(deps, message="you worthless piece of garbage")
    events = await turn(deps, message="I'll find where you work, idiot")
    esc = escalation(events)
    assert esc.reason == "abusive_customer"
    ticket = deps.tickets.get(esc.ticket_id)
    assert ticket.team == "general" and ticket.packet["briefing"]["conduct"] == "Abusive in 2 messages"
    assert text(events) == templates.abuse_ended(esc.ticket_id)
    assert deps.sessions.get(SID).ai_stopped


async def test_after_the_ai_stops_it_makes_no_model_call_and_repeats_the_stopped_line():
    deps = make_deps(C("other", abusive=True), C("other", abusive=True))
    await turn(deps, message="garbage")
    await turn(deps, message="idiot")
    calls = len(deps.llm.prompts)
    events = await turn(deps, message="hello?")  # the fake classifier has no script left: a call would fail
    assert text(events) == templates.AI_STOPPED and len(deps.llm.prompts) == calls


async def test_abuse_while_a_ticket_is_open_tags_that_ticket_instead_of_filing_another():
    deps = make_deps(C("wants_human"), C("other", abusive=True), C("other", abusive=True))
    tid = escalation(await turn(deps, message="person please")).ticket_id
    await turn(deps, message="you morons")
    events = await turn(deps, message="you useless morons, I hope you all get fired")
    assert len(deps.tickets.all()) == 1 and escalation(events) is None
    assert deps.tickets.get(tid).packet["briefing"]["conduct"] == "Abusive in 2 messages"
    assert text(events) == templates.abuse_ended(tid)


async def test_one_abusive_message_does_not_hand_the_chat_to_a_person():
    deps = make_deps(C("policy_question", frustrated=True), C("policy_question", frustrated=True, abusive=True))
    await turn(deps, message="this is so annoying")
    events = await turn(deps, message="you stupid bot")  # second frustrated message, but abuse is handled first
    assert escalation(events) is None and templates.ABUSE_BOUNDARY in text(events)


async def test_a_person_can_take_over_and_handing_back_turns_the_ai_on_again():
    deps = make_deps(C("other", abusive=True), C("other", abusive=True), C("policy_question"))
    await turn(deps, message="garbage")
    await turn(deps, message="idiot")
    desk = deps.for_workspace(SID)
    console.take_over(desk, console.Actor("Ana"), SID)
    console.release(desk, SID)
    state = deps.sessions.get(SID)
    assert not state.ai_stopped and state.abuse_count == 0
    assert text(await turn(deps, message="sorry, how do refunds work?")) != templates.AI_STOPPED


def test_the_abuse_replies_are_professional_and_promise_nothing():
    for reply in (templates.ABUSE_BOUNDARY, templates.abuse_ended("tk_1"), templates.AI_STOPPED):
        assert tone_gate(reply).passed and promise_gate(reply).passed, reply


def test_the_classifier_separates_abuse_from_swearing_about_the_problem():
    assert "abusive" in CLASSIFY_SYSTEM and "about the problem" in CLASSIFY_SYSTEM


async def test_ending_for_abuse_alerts_the_team_once_with_ids_only():
    deps = make_deps(C("other", abusive=True), C("other", abusive=True), C("other", abusive=True))
    await turn(deps, message="garbage")
    assert deps.alerts.sent == []
    events = await turn(deps, message="I'll find where you work, idiot")
    await turn(deps, message="hello?")  # already stopped: no second alert
    [alert] = deps.alerts.sent
    assert (alert.kind, alert.ticket_id, alert.asks) == ("abusive_customer", escalation(events).ticket_id, 2)
    assert "idiot" not in str(alert)
