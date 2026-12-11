"""Replies follow what the customer just said, and the agent never sends the same question three times in a row
(log D59, D60, F23 to F25). No test calls Gemini or the database.
"""

from app.agent import templates
from app.agent.nodes import hide_card_numbers
from app.agent.state import MAX_IDENTITY_ATTEMPTS
from tests.test_orchestrator import C, MAYA, FakeLLM, escalation, make_deps, text, tools, turn, with_llm, within_policy

SID = "session-0001"


class RecordingLLM(FakeLLM):
    """Keeps every message the classifier was given."""

    def __init__(self, script) -> None:
        super().__init__(script)
        self.seen: list[str] = []

    async def classify(self, message: str, recent_turns: str):
        self.seen.append(message)
        return await super().classify(message, recent_turns)


# --- identity details ------------------------------------------------------------

async def test_digits_of_the_wrong_length_are_questioned_not_checked():
    deps = make_deps(C("refund_request"), C("provide_identity"))
    await turn(deps)
    events = await turn(deps, message="my card ends in 42")
    assert text(events) == templates.DIGITS_WRONG_LENGTH and tools(events) == []
    assert deps.sessions.get(SID).identity_failures == 0


async def test_short_digits_the_classifier_reports_are_questioned_too():  # seen live: last4="42" (log F26)
    deps = make_deps(C("refund_request"), C("provide_identity", last4="42"))
    await turn(deps)
    events = await turn(deps, message="my card ends 42")
    assert text(events) == templates.DIGITS_WRONG_LENGTH and tools(events) == []


async def test_an_email_the_classifier_completed_is_questioned():  # seen live: "dev@example" -> dev@example.com (F26)
    deps = make_deps(C("refund_request"), C("provide_identity", email="dev@example.com"))
    await turn(deps)
    events = await turn(deps, message="dev@example")
    assert text(events) == templates.EMAIL_INVALID and tools(events) == []


async def test_an_email_written_in_capitals_still_counts():
    deps = make_deps(C("provide_identity", email="maya@example.com", last4="4242"))
    events = await turn(deps, message="Maya@Example.com 4242")
    assert "verify_account" in tools(events)


async def test_digits_inside_an_email_are_not_mistaken_for_card_digits():
    deps = make_deps(C("refund_request"), C("provide_identity", email="maya42@example.com"))
    await turn(deps)
    assert text(await turn(deps, message="maya42@example.com")) == templates.ASK_LAST4


async def test_the_lock_says_correct_details_are_not_checked_then_gets_shorter():
    wrong = [C("provide_identity", email="maya@example.com", last4=d) for d in ("1111", "2222", "3333")]
    deps = make_deps(*wrong, C("provide_identity", **MAYA), C("provide_identity", **MAYA))
    for _ in range(MAX_IDENTITY_ATTEMPTS):
        await turn(deps)
    ticket_id = deps.sessions.get(SID).open_ticket_id
    first, second = text(await turn(deps)), text(await turn(deps))
    assert first == templates.identity_locked(ticket_id, again=False) and "even correct ones" in first
    assert second == templates.identity_locked(ticket_id, again=True) and ticket_id in second


# --- charges ----------------------------------------------------------------------

async def test_all_of_it_files_the_refund_when_the_classifier_copies_the_charge_date():  # live probe, log F24
    deps = make_deps(C("refund_request", **MAYA), C("refund_request", amount_usd=30.0, charge_ref="2026-11-05"))
    assert text(await turn(deps)).startswith("I can see a charge")
    assert within_policy(await turn(deps))


async def test_unknown_invoice_gets_a_hint_then_goes_to_a_person():
    refs = [C("refund_request", charge_ref=r) for r in ("INV-998", "INV-997")]
    deps = make_deps(C("refund_request", charge_ref="INV-999", **MAYA), *refs)
    first, second = text(await turn(deps)), text(await turn(deps))
    assert first != second and "the month" in second
    assert escalation(await turn(deps)).reason == "charge_dispute_unresolved"


# --- small talk -------------------------------------------------------------------

async def test_thanks_after_the_first_turn_does_not_restart_the_chat():
    deps = make_deps(C("other"), C("other"), C("other"))
    assert text(await turn(deps, message="hi")) == templates.GREETING
    assert text(await turn(deps, message="thanks!")) == templates.YOURE_WELCOME
    assert text(await turn(deps, message="ok")) == templates.ANYTHING_ELSE


# --- a new issue while a ticket is open (log D60) ---------------------------------

async def test_the_same_issue_again_still_waits_for_the_person():
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA), C("refund_request", amount_usd=20))
    first = escalation(await turn(deps)).ticket_id
    assert text(await turn(deps)) == templates.awaiting_human(first)


async def test_a_different_issue_while_a_ticket_is_open_is_handled_not_parked():
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA), C("billing_dispute"))
    first = escalation(await turn(deps)).ticket_id
    second = await turn(deps)
    assert text(second) != templates.awaiting_human(first)
    assert "lookup_charges" in tools(second)


async def test_a_different_issue_that_needs_a_person_opens_a_second_ticket():
    deps = make_deps(C("wants_human"), C("refund_request", amount_usd=30, **MAYA))
    first = escalation(await turn(deps)).ticket_id
    second = escalation(await turn(deps))
    assert second is not None and second.ticket_id != first
    assert len(deps.tickets.all()) == 2


# --- the same question three times (log D59) --------------------------------------

async def test_the_same_question_gets_a_way_out_then_goes_to_a_person():
    deps = make_deps(C("refund_request"), C("refund_request"), C("refund_request"))
    first, second = text(await turn(deps)), text(await turn(deps))
    assert first == templates.ASK_IDENTITY
    assert second == f"{templates.ASK_IDENTITY} {templates.REPEAT_NUDGE}"
    assert escalation(await turn(deps)).reason == "stuck_in_loop"


async def test_small_talk_may_repeat_without_a_ticket():
    deps = make_deps(*[C("other")] * 4)
    for _ in range(4):
        events = await turn(deps, message="ok")
    assert escalation(events) is None and deps.tickets.all() == ()


# --- full card numbers (log F25) --------------------------------------------------

def test_a_full_card_number_keeps_only_its_last_4():
    assert hide_card_numbers("it's 4242 4242 4242 4242 thanks") == ("it's card ending 4242 thanks", True)
    assert hide_card_numbers("4000-0000-0000-0002") == ("card ending 0002", True)
    assert hide_card_numbers("refund $30 on in_m1, ends 4242") == ("refund $30 on in_m1, ends 4242", False)


async def test_a_full_card_number_never_reaches_history_transcript_or_classifier():
    llm = RecordingLLM([C("provide_identity", **MAYA)])
    deps = with_llm(make_deps(), llm)
    events = await turn(deps, message="maya@example.com 4242424242424242")
    assert text(events).startswith(templates.CARD_NUMBER_HIDDEN)
    stored = [t for _, t in deps.sessions.get(SID).history] + [e.text for e in deps.transcripts.get(SID).entries]
    assert not any("4242424242424242" in t for t in stored)
    assert llm.seen == ["[email_1] card ending 4242"]  # and since D72 the email is a placeholder too
