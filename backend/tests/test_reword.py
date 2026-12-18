"""Model-written wording for safe fixed replies, stage 1: identity asks and small talk (log D67).

Code still chooses every reply; the model may only reword it, and a gate falls back to the fixed text."""

from dataclasses import replace

import pytest

from app.agent import templates
from app.agent.guardrails import reword_gate
from app.agent.llm import LLMError
from tests.test_orchestrator import MAYA, C, make_deps, text, turn


# --- the gate ---------------------------------------------------------------

MISMATCH = templates.identity_not_verified(2)


@pytest.mark.parametrize("reworded", [
    "Certainly. To find your account, could you send the email you signed up with and the last 4 digits of your card?",
    "Happy to help. I'll just need your account email and the last four digits of the card you pay with.",
])
def test_gate_passes_a_faithful_rewording(reworded):
    assert reword_gate(templates.IDENTITY_REQUEST, reworded).passed


def test_gate_keeps_the_tries_left_count_in_digits_or_words():
    kept = "Sorry, those don't match what we have. Please check your email and the last 4 digits; you have two more tries."
    dropped = "Sorry, those don't match what we have. Please check your email and the last 4 digits, then try again."
    assert reword_gate(MISMATCH, kept).passed
    assert not reword_gate(MISMATCH, dropped).passed


@pytest.mark.parametrize("reworded", [
    "Sure, please send your email and the last 4 digits. It takes about 5 minutes.",   # a new number
    "Please send your email and last 4 digits [refunds:1:0].",                         # a citation
    "Please send the email, for example maya@example.com, and the last 4 digits.",    # an email address
    "Please send them, or reset at https://example.com/reset.",                       # a link
    "You're verified! Now send the last 4 digits of your card and your email.",       # a claim of state
    "Thanks, Maya. Please send the email and the last 4 digits of your card.",        # a name guessed from the email
    "Send your email and last 4 digits and I'll refund you right away.",              # a promise
    "",                                                                                # nothing
    "Please send your email and the last 4 digits of your card. " * 8,                 # far too long
])
def test_gate_rejects_rewordings_that_add_or_claim_anything(reworded):
    assert not reword_gate(templates.IDENTITY_REQUEST, reworded).passed


@pytest.mark.parametrize("reworded", [
    "Your email doesn't match our records. Please check it; you have 2 more tries.",
    "The card digits you sent are wrong. Please check both; you have 2 more tries.",
])
def test_gate_rejects_saying_which_detail_was_wrong(reworded):  # log D59: that would confirm the email exists
    assert not reword_gate(MISMATCH, reworded).passed


# --- in the conversation ----------------------------------------------------

def with_rewording(deps):
    return replace(deps, settings=deps.settings.model_copy(update={"reword_fixed_replies": True}))


FRIENDLY = "Of course. Could you send the email on your account and the last 4 digits of your card?"


async def test_identity_ask_is_reworded_when_the_gate_passes():
    deps = with_rewording(make_deps(C("refund_request", amount_usd=30), answers=[FRIENDLY]))
    assert text(await turn(deps, message="hi i need money back")) == f"{FRIENDLY} {templates.IDENTITY_OPTIONS}"  # log D108


async def test_reword_prompt_has_the_fixed_reply_and_message_but_no_account_data():
    deps = with_rewording(make_deps(C("refund_request", amount_usd=30), answers=[FRIENDLY]))
    await turn(deps, message="hi i need money back")
    prompt = deps.llm.prompts[-1]
    assert templates.IDENTITY_REQUEST in prompt and "hi i need money back" in prompt
    assert "4242" not in prompt and "Maya" not in prompt


async def test_rejected_rewording_falls_back_to_the_fixed_reply():
    deps = with_rewording(make_deps(C("refund_request", amount_usd=30),
                                    answers=["I'll refund you as soon as you send your email and last 4 digits."]))
    assert text(await turn(deps)) == templates.ASK_IDENTITY


async def test_model_error_falls_back_to_the_fixed_reply():
    deps = with_rewording(make_deps(C("refund_request", amount_usd=30)))

    async def failing(system, prompt):
        raise LLMError("busy", retryable=True, code="model_unavailable")

    deps.llm.generate = failing
    assert text(await turn(deps)) == templates.ASK_IDENTITY


async def test_lock_reply_is_never_reworded():
    deps = with_rewording(make_deps(*[C("provide_identity", email="maya@example.com", last4="0000")] * 4))
    for _ in range(3):
        await turn(deps)
    prompts_before = len(deps.llm.prompts)
    await turn(deps)  # the reply after the lock
    assert len(deps.llm.prompts) == prompts_before


async def test_rewording_is_off_by_default_in_tests():
    deps = make_deps(C("refund_request", amount_usd=30))
    assert text(await turn(deps)) == templates.ASK_IDENTITY and deps.llm.prompts == []


async def test_verified_refund_flow_is_unchanged_by_rewording():
    deps = with_rewording(make_deps(C("refund_request", amount_usd=30, **MAYA)))
    assert "I've filed your request" in text(await turn(deps))
