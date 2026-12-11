"""The agent stays professional at all times (log D79). Prompts ask for it; code enforces it: a model answer or
rewording with emoji, exclamation marks, slang, swearing or talking down is rejected, even when the customer is rude,
and every fixed reply meets the same bar."""

import pytest

from app.agent import templates
from app.agent.guardrails import reword_gate, tone_gate
from tests.test_orchestrator import ANSWER, C, escalation, make_deps, text, turn

UNPROFESSIONAL = (
    "Great news! Refunds go back to your card [refunds:1:0].",
    "No worries, refunds go back to your card [refunds:1:0].",
    "Yeah, refunds go back to your card [refunds:1:0].",
    "Refunds go back to your card 😊 [refunds:1:0].",
    "Lol, refunds go back to your card [refunds:1:0].",
    "That's a damn shame, refunds go back to your card [refunds:1:0].",
    "Gonna be honest, refunds go back to your card [refunds:1:0].",
    "Calm down, refunds go back to your card [refunds:1:0].",
    "As I already told you, refunds go back to your card [refunds:1:0].",
)
PROFESSIONAL = (
    "I'm sorry for the trouble. Refunds go back to the card that was charged [refunds:1:0].",
    "Refunds go back to the card that was charged, usually within 5 to 10 business days [refunds:1:0].",
    "Only workspace owners and billing admins can open the billing page [troubleshooting:3:0].",
    "Thank you for your patience. We never need your PIN [glossary:2:0].",
    "Hello. The cooling-off period is 14 days [refunds:2:0].",
)


@pytest.mark.parametrize("answer", UNPROFESSIONAL)
def test_unprofessional_wording_is_blocked(answer):
    assert not tone_gate(answer).passed


@pytest.mark.parametrize("answer", PROFESSIONAL)
def test_professional_wording_passes(answer):
    assert tone_gate(answer).passed


def _fixed_replies() -> list[str]:
    constants = [v for k, v in vars(templates).items()
                 if k.isupper() and isinstance(v, str) and not k.endswith(("_SYSTEM", "_PROMPT"))]
    dicts = [v for k, d in vars(templates).items() if k.isupper() and isinstance(d, dict)
             for v in d.values() if isinstance(v, str)]
    made = [templates.ticket_status("tk_1", True), templates.ticket_status_again("tk_1", False),
            templates.team_alerted("tk_1", True, False), templates.team_alerted("tk_1", False, True),
            templates.picked_up("Kim", "billing", "tk_1"), templates.identity_not_verified(1),
            templates.escalated("customer_requested_human", "tk_1", "billing", False)]
    return constants + dicts + made


def test_every_fixed_reply_is_professional():
    for reply in _fixed_replies():
        assert tone_gate(reply).passed, reply


async def test_an_unprofessional_draft_to_a_rude_customer_is_rewritten():
    deps = make_deps(C("policy_question", frustrated=True), answers=["Calm down. " + ANSWER, ANSWER])
    events = await turn(deps, message="your stupid billing page is broken, fix it")
    assert text(events) == f"{templates.CALM_FIRST} {ANSWER}" and escalation(events) is None


async def test_two_unprofessional_drafts_go_to_a_person():
    deps = make_deps(C("policy_question"), answers=["Yeah! " + ANSWER, "Yeah! " + ANSWER])
    assert escalation(await turn(deps, message="how do refunds work")).reason == "unprofessional_answer"


def test_a_rewording_with_casual_tone_is_rejected():
    assert not reword_gate(templates.ALREADY_VERIFIED, "Yep, you're verified! What can I do for you?").passed
    assert reword_gate(templates.ALREADY_VERIFIED, "You're verified already. How can I help you?").passed


def test_every_prompt_that_writes_to_customers_asks_for_a_professional_tone():
    for prompt in (templates.RESPOND_SYSTEM, templates.REWORD_SYSTEM, templates.VOICE_SYSTEM_PROMPT):
        assert "professional" in prompt.lower(), prompt[:60]
        assert "rude" in prompt.lower(), prompt[:60]
