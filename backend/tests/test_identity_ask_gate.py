"""The answer model never asks for identity (log D75, fixes L53). Whether a question needs the account is decided in
code, which sends the fixed identity ask; a model draft that asks for an email or card digits is rejected and
rewritten, and two such drafts go to a person."""

from app.agent import templates
from app.agent.guardrails import identity_ask_gate
from tests.test_orchestrator import ANSWER, C, escalation, make_deps, text, turn

SIM_DRAFT = ("Since your account is not verified, I need your email address and the last four digits of the card you "
             "pay with to help with your charge or bill [troubleshooting:3:0].")
CITED_DRAFT = SIM_DRAFT.replace("troubleshooting:3:0", "refunds:1:0")  # cites what the fake retriever returns


def test_drafts_that_ask_for_identity_are_blocked():
    for ask in (SIM_DRAFT,
                "Please share the email on your account and the last 4 digits of your card [refunds:1:0].",
                "What's your email address? [refunds:1:0]",
                "Could you confirm your card number for me [refunds:1:0]?",
                "Can you tell me the last four digits of your card [refunds:1:0]?"):
        assert not identity_ask_gate(ask).passed, ask


def test_mentions_that_are_not_asks_pass():
    for fine in ("The decision is sent to the email address on your account [refunds:9:0].",
                 "Refunds go back to the card that was charged [refunds:4:0].",
                 "On the sign-in page, type your email address and choose Forgot password [troubleshooting:1:0].",
                 "Card refunds typically appear within 5 to 10 business days [refunds:4:0]."):
        assert identity_ask_gate(fine).passed, fine


async def test_a_troubleshooting_draft_asking_for_card_digits_is_rewritten():
    deps = make_deps(C("policy_question", search_query="billing page will not load"), answers=[CITED_DRAFT, ANSWER])
    events = await turn(deps, message="Your billing page won't load AGAIN")
    assert text(events) == ANSWER and escalation(events) is None


async def test_two_drafts_asking_for_identity_go_to_a_person():
    deps = make_deps(C("policy_question"), answers=[CITED_DRAFT, CITED_DRAFT])
    esc = escalation(await turn(deps, message="the page is blank"))
    assert esc.reason == "identity_ask_in_answer"
    assert "identity_ask_in_answer" in templates.TICKET_SUMMARIES


def test_the_prompt_leaves_identity_to_code():
    prompt = templates.RESPOND_SYSTEM
    assert "Never ask for the customer's email address, card digits" in prompt
    assert "ask for the\n  email address and the last 4 digits" not in prompt
