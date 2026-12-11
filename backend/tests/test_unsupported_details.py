"""Every number, link and email in an answer must appear in what the model was given: the policy excerpts, the
customer's messages or their account facts (log D85, from P34). Replyze's `unsupported_details` does the same; the
grounding gate only checked that a citation exists, not that "5 to 10 business days" is in it."""

from app.agent import templates
from app.agent.guardrails import detail_gate, unsupported_details
from tests.test_orchestrator import ANSWER, C, escalation, make_deps, text, turn

SOURCES = ("[refunds:1:0] Refund method and timing: Refunds go back to the original payment method within 5 to 10 "
           "business days. Charges up to 1,000 USD. Contact billing@example.com or https://help.example.com/refunds.\n"
           "Customer account: {'charge_amount': 87.0, 'billed_on': '2026-11-05'}\nCustomer: can I get $30 back?")


def test_numbers_from_the_policy_pass():
    assert unsupported_details("Refunds arrive within 5 to 10 business days [refunds:1:0].", SOURCES) == []


def test_a_number_nobody_gave_is_flagged():
    assert unsupported_details("Refunds arrive within 3 business days [refunds:1:0].", SOURCES) == ["3"]


def test_the_same_number_in_another_format_passes():
    answer = "Your charge of $87.00 on November 5, 2026 is above $30, and the cap is 1000 USD [refunds:1:0]."
    assert unsupported_details(answer, SOURCES) == []


def test_citation_ids_and_list_numbers_are_not_facts():
    answer = "Here is how:\n1. Open Billing [refunds:1:0].\n2. Pick the invoice [refunds:1:0]."
    assert unsupported_details(answer, SOURCES) == []


def test_links_and_emails_must_appear_in_the_sources():
    good = "Write to billing@example.com or see https://help.example.com/refunds [refunds:1:0]."
    bad = "Write to refunds@example.com or see https://example.com/fast-refund [refunds:1:0]."
    assert unsupported_details(good, SOURCES) == []
    assert unsupported_details(bad, SOURCES) == ["https://example.com/fast-refund", "refunds@example.com"]


def test_the_gate_names_the_reason():
    assert detail_gate("Refunds take 3 days [refunds:1:0].", SOURCES).reason == "unsupported_detail"
    assert detail_gate("Refunds take 5 to 10 business days [refunds:1:0].", SOURCES).passed


async def test_an_answer_with_an_invented_number_is_rewritten():
    deps = make_deps(C("policy_question"), answers=["Refunds take 3 business days [refunds:1:0].", ANSWER])
    assert text(await turn(deps, message="how long do refunds take?")) == ANSWER


async def test_two_answers_with_invented_numbers_go_to_a_person():
    bad = "Refunds take 3 business days [refunds:1:0]."
    deps = make_deps(C("policy_question"), answers=[bad, bad])
    assert escalation(await turn(deps, message="how long do refunds take?")).reason == "unsupported_detail"


async def test_a_number_the_customer_gave_can_be_repeated():
    deps = make_deps(C("policy_question"), answers=["A refund of $45 is reviewed by the Billing team [refunds:1:0]."])
    assert "$45" in text(await turn(deps, message="can I get $45 back?"))


def test_the_new_reason_has_customer_and_ticket_wording():
    assert "unsupported_detail" in templates.ESCALATION_LEAD and "unsupported_detail" in templates.TICKET_SUMMARIES
