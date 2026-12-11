"""Frustration routing (log D70, closes P22's second half). The model labels frustration; code decides what it does:
the second frustrated message goes to a person before the customer has to ask, and any ticket filed after one is high
priority. Handoff guides (Kustomer, Cresta) recommend this; Klarna's reversal is what happens without it."""

from app.agent import templates
from tests.test_orchestrator import MAYA, C, escalation, make_deps, text, turn


async def test_one_frustrated_message_is_answered_normally():
    deps = make_deps(C("policy_question", frustrated=True))
    events = await turn(deps, message="this billing page is driving me mad, how do I download an invoice")
    assert escalation(events) is None
    assert deps.sessions.get("session-0001").frustrated_turns == 1


async def test_the_second_frustrated_message_goes_to_a_person_before_they_ask():
    deps = make_deps(C("policy_question", frustrated=True), C("policy_question", frustrated=True))
    await turn(deps, message="this is so annoying")
    events = await turn(deps, message="still not working, ridiculous")
    esc = escalation(events)
    assert (esc.reason, esc.priority) == ("customer_frustrated", "high")
    assert text(events).startswith(templates.ESCALATION_LEAD["customer_frustrated"])


async def test_a_ticket_filed_after_frustration_is_high_priority():
    deps = make_deps(C("policy_question", frustrated=True), C("wants_human"))
    await turn(deps, message="ugh this is useless")
    esc = escalation(await turn(deps, message="person please"))
    assert (esc.reason, esc.priority) == ("customer_requested_human", "high")
    briefing = deps.tickets.get(esc.ticket_id).packet["briefing"]
    assert briefing["mood"] == "Frustrated in 1 message"


async def test_a_frustrated_refund_request_is_still_filed_as_a_refund():
    deps = make_deps(C("refund_request", amount_usd=30, frustrated=True, **MAYA),)
    esc = escalation(await turn(deps, message="I'm fed up, refund $30 now"))
    assert (esc.reason, esc.priority) == ("refund_request", "high")


async def test_no_extra_ticket_while_a_person_is_already_coming():
    deps = make_deps(C("wants_human"), C("policy_question", frustrated=True), C("policy_question", frustrated=True))
    await turn(deps, message="person please")
    await turn(deps, message="this is taking forever")
    events = await turn(deps, message="seriously, how long")
    assert escalation(events) is None
    assert len(deps.tickets.all()) == 1


async def test_a_calm_customer_has_no_mood_line():
    deps = make_deps(C("wants_human"))
    esc = escalation(await turn(deps, message="person please"))
    assert deps.tickets.get(esc.ticket_id).packet["briefing"]["mood"] is None


# The mood line keeps up while the ticket is open (log D83): frustration after filing reaches the ticket too, next to
# the mood recorded at filing, so the person who picks it up sees how the wait is going.

async def test_frustration_while_waiting_updates_the_open_ticket():
    deps = make_deps(C("wants_human"), C("other", frustrated=True), C("other", frustrated=True))
    tid = escalation(await turn(deps, message="person please")).ticket_id
    await turn(deps, message="this is taking forever")
    assert deps.tickets.get(tid).packet["briefing"]["mood_waiting"] == "Frustrated in 1 message while waiting"
    await turn(deps, message="seriously, still nothing")
    briefing = deps.tickets.get(tid).packet["briefing"]
    assert briefing["mood_waiting"] == "Frustrated in 2 messages while waiting"
    assert briefing["mood"] is None  # the mood at filing is kept as it was


async def test_a_calm_message_while_waiting_adds_no_mood():
    deps = make_deps(C("wants_human"), C("other"))
    tid = escalation(await turn(deps, message="person please")).ticket_id
    await turn(deps, message="ok, thanks")
    assert "mood_waiting" not in deps.tickets.get(tid).packet["briefing"]
