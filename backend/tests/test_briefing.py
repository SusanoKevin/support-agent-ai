"""The handoff briefing on every ticket (log D69): what the person needs before they say a word to the customer,
built in code from state and the transcript, so nothing in it is model-written. Zendesk, Ada and Twilio all put
the reason, what was tried, what the customer was told and identity in the agent's first view."""

from app.agent import templates
from tests.test_orchestrator import ANSWER, MAYA, C, escalation, make_deps, turn


def briefing(deps, events):
    return deps.tickets.get(escalation(events).ticket_id).packet["briefing"]


async def test_an_unverified_customer_who_asks_for_a_person():
    deps = make_deps(C("policy_question"), C("wants_human"))
    await turn(deps, message="My invoice page shows the wrong company name")
    events = await turn(deps, message="this is useless, get me a person")
    b = briefing(deps, events)
    assert b["problem"] == "My invoice page shows the wrong company name"
    assert b["latest"] == "this is useless, get me a person"
    assert b["why_now"] == templates.TICKET_SUMMARIES["customer_requested_human"]
    assert b["identity"] == "Not verified"
    assert b["customer_was_told"] == [ANSWER]
    assert b["customer_messages"] == 2 and b["pushback"] == 0


async def test_a_refund_request_says_who_it_is_and_what_was_checked():
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA))
    events = await turn(deps, message="Refund $30 on in_m1 please, maya@example.com 4242")
    b = briefing(deps, events)
    assert b["identity"].startswith("Verified as Maya")
    assert "Looked up charges" in b["checked"] and "Checked the refund rules: within policy" in b["checked"]
    assert "[email]" in b["problem"] and "maya@example.com" not in b["problem"]


async def test_failed_identity_tries_are_counted():
    deps = make_deps(C("refund_request", email="maya@example.com", last4="0000"), C("wants_human"))
    await turn(deps)
    b = briefing(deps, await turn(deps, message="person please"))
    assert b["identity"] == "Not verified: 1 failed try"


async def test_what_the_customer_was_told_keeps_the_last_three_replies_masked():
    deps = make_deps(*[C("policy_question")] * 4, C("wants_human"),
                     answers=["one [refunds:1:0]", "two [refunds:1:0]", "invoice 88001234 [refunds:1:0]",
                              "four [refunds:1:0]"])
    for n in range(4):  # the long number comes from the customer: answers may only repeat what they were given (D85)
        await turn(deps, message="about invoice 88001234" if n == 2 else f"question {n}")
    b = briefing(deps, await turn(deps, message="person"))
    assert b["customer_was_told"] == ["two [refunds:1:0]", "invoice **** [refunds:1:0]", "four [refunds:1:0]"]


async def test_earlier_tickets_from_the_same_chat_are_listed():
    deps = make_deps(C("wants_human"), C("refund_request", amount_usd=30, **MAYA))
    first = escalation(await turn(deps, message="person please"))
    b = briefing(deps, await turn(deps, message="also refund $30 on in_m1"))
    assert [t["ticket_id"] for t in b["earlier_tickets"]] == [first.ticket_id]
    assert b["earlier_tickets"][0]["status"] == "open"
