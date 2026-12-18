"""Email addresses and phone numbers never reach a model (log D72). Like Salesforce's trust layer: placeholders go out,
code puts the real values back. The classifier copies a placeholder, so identity checks still work."""

from dataclasses import replace

import pytest

from app.agent.llm import Classification, LLMReply
from app.agent import pii
from app.agent.pii import mask, restore
from app.agent import templates
from tests.test_orchestrator import DEV, FakeLLM, C, make_deps, text, turn

EMAIL = "maya@example.com"


class RecordingLLM(FakeLLM):
    """Records everything sent to the model, so a test can show what it never saw."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.seen: list[str] = []

    async def classify(self, message: str, recent_turns: str) -> LLMReply[Classification]:
        self.seen.extend([message, recent_turns])
        return await super().classify(message, recent_turns)

    async def generate(self, system: str, prompt: str) -> LLMReply[str]:
        self.seen.extend([system, prompt])
        return await super().generate(system, prompt)


def recording_deps(*script, answers=None):
    deps = make_deps(*script, answers=answers)
    llm = RecordingLLM(list(script), answers)
    return replace(deps, llm=llm), llm


# --- mask and restore ----------------------------------------------------------------------------------------

def test_emails_and_phone_numbers_become_numbered_placeholders():
    masked = mask("I'm maya@example.com, call +1 (415) 555-0100 or maya@example.com")
    assert masked.text == "I'm [email_1], call [phone_1] or [email_1]"
    assert dict(masked.values) == {"[email_1]": EMAIL, "[phone_1]": "+1 (415) 555-0100"}


def test_amounts_dates_invoices_and_last_four_are_left_alone():
    message = "Refund $30.00 on in_m1 billed 2026-11-19, card ending 4242, ticket tk_8f3a21"
    assert mask(message).text == message


def test_a_second_text_reuses_the_same_placeholders():
    first = mask("maya@example.com")
    second = mask("still maya@example.com, or dev@example.com", first.values)
    assert second.text == "still [email_1], or [email_2]"


def test_restore_puts_values_back_and_accepts_a_placeholder_without_brackets():
    values = mask("maya@example.com").values
    assert restore("Thanks [email_1]!", values) == f"Thanks {EMAIL}!"
    assert restore("email_1", values) == EMAIL
    assert restore("maya at example dot com", values) == "maya at example dot com"


# --- the agent ---------------------------------------------------------------------------------------------------

async def test_no_model_call_sees_the_email():
    deps, llm = recording_deps(C("policy_question"), C("refund_request", amount_usd=30, email="[email_1]", last4="4242"))
    await turn(deps, message=f"how do refunds work? I'm {EMAIL}")
    events = await turn(deps, message=f"refund $30 on in_m1, {EMAIL}, last 4 is 4242")
    assert all(EMAIL not in seen for seen in llm.seen)
    assert any("[email_1]" in seen for seen in llm.seen)
    assert deps.sessions.get("session-0001").account.email == EMAIL  # the placeholder was restored and verified
    assert "ticket" in text(events).lower()


async def test_a_placeholder_the_model_copied_without_brackets_still_verifies():
    deps, _ = recording_deps(C("refund_request", amount_usd=30, email="email_1", last4="4242"))
    await turn(deps, message=f"refund $30 on in_m1, {EMAIL} 4242")
    assert deps.sessions.get("session-0001").account is not None


async def test_an_answer_that_echoes_a_placeholder_shows_the_customer_their_own_details():
    deps, _ = recording_deps(C("policy_question"), answers=["We will write to [email_1] [refunds:1:0]."])
    events = await turn(deps, message=f"where do receipts go? {EMAIL}")
    assert EMAIL in text(events) and "[email_1]" not in text(events)


async def test_a_placeholder_the_customer_did_not_type_is_dropped():
    # live sim: a verified customer asked a plain question and got "linked to another account"; a placeholder the
    # classifier invents or copies from earlier turns must never count as a new email (log D72)
    deps = make_deps(C("provide_identity", **DEV), C("billing_dispute", email="[email_2]"))
    await turn(deps, message="dev@example.com 1881")
    events = await turn(deps, message="Will someone tell me if one of them is a mistake?")
    assert text(events) != templates.LINKED_TO_ANOTHER_ACCOUNT


@pytest.mark.parametrize(("typed", "shown"), [
    ("maya@example.com, last 4 is 4242", "m•••@example.com, last 4 is ••••"),
    ("sorry, 1883", "sorry, ••••"),
    ("refund $1450 on in_d1 for 2026-11", "refund $1450 on in_d1 for 2026-11"),
    ("order 123456 and ticket tk_1a2b", "order 123456 and ticket tk_1a2b"),
])
def test_display_hides_emails_and_card_digits_but_keeps_amounts_dates_and_ids(typed, shown):
    assert pii.for_display(typed, hide_digits=True) == shown


def test_display_without_digit_hiding_keeps_numbers():
    assert pii.for_display("Card ending 4242 for maya@example.com", hide_digits=False) == "Card ending 4242 for m•••@example.com"
