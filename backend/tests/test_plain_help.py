"""Fixes from testing the agent as an 80-year-old customer who is not comfortable with computers (log D61).

No test calls Gemini or the database.
"""

from app.agent import templates
from app.agent.guardrails import promise_gate
from app.agent.nodes import match_charge
from app.agent.state import STATUS_LABELS
from app.help import load_help
from tests.test_orchestrator import (
    ANSWER, C, DEV, MAYA, FakeRetriever, escalation, make_deps, text, tools, turn, within_policy,
)

SID = "session-0001"
LOW = 0.3  # below RAG_MIN_SIMILARITY


# --- 1. the answer model never claims it did something --------------------------------

def test_claims_of_passing_or_filing_are_blocked_in_model_answers():
    for claim in ("I have passed your details to our Billing team for review [refunds:1:0].",
                  "I've filed a ticket for you [refunds:1:0].",
                  "We have forwarded this to a specialist [refunds:1:0].",
                  "I've sent your request to the team [refunds:1:0]."):
        assert not promise_gate(claim).passed, claim
    for fine in ("The Billing team reviews refund requests [refunds:1:0].",
                 "The assistant creates one support ticket for the review [escalation:2:0].",
                 "Your refund was issued on November 16 [refunds:1:0]."):
        assert promise_gate(fine).passed, fine


async def test_a_claimed_handoff_is_regenerated_and_never_shown():
    claim = "I have passed your details to our Billing team for review [refunds:1:0]."
    deps = make_deps(C("policy_question"), answers=[claim, ANSWER])
    assert text(await turn(deps)) == ANSWER


# --- 2. simple questions do not open tickets ------------------------------------------

async def test_asking_what_the_last_4_digits_are_gets_an_explanation_not_a_ticket():
    deps = make_deps(C("refund_request"), C("policy_question"))
    await turn(deps)
    events = await turn(deps, message="What is the last 4 digits? Do you mean my pin number?")
    assert text(events) == templates.IDENTITY_HELP
    assert "PIN" in templates.IDENTITY_HELP and tools(events) == [] and escalation(events) is None


async def test_low_confidence_asks_to_rephrase_once_then_files():
    deps = make_deps(C("policy_question"), C("policy_question"), retriever=FakeRetriever(similarity=LOW))
    first = await turn(deps)
    assert text(first) == templates.REPHRASE and escalation(first) is None
    assert escalation(await turn(deps)).reason == "low_retrieval_confidence"


async def test_a_refund_request_with_low_confidence_still_goes_to_a_person():
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA), retriever=FakeRetriever(similarity=LOW))
    assert escalation(await turn(deps)).reason == "low_retrieval_confidence"


def test_the_glossary_explains_everyday_words():
    glossary = {a.doc: a for a in load_help()}["glossary"]
    headings = {s.heading for s in glossary.sections}
    assert {"Invoice", "Ticket number", "Last 4 digits of your card"} <= headings


# --- 3. real messages are not swallowed as small talk --------------------------------

async def test_a_question_labelled_small_talk_is_looked_up():
    deps = make_deps(C("other"), C("other", search_query="refund by cheque"))
    await turn(deps, message="hi")
    events = await turn(deps, message="can you send me a cheque in the post instead?")
    assert "retrieve_policy" in tools(events) and text(events) == ANSWER


async def test_did_you_fix_it_with_a_ticket_open_gives_the_ticket_status():
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA), C("other", asks_ticket_status=True))
    ticket_id = escalation(await turn(deps)).ticket_id
    reply = text(await turn(deps, message="did you fix it?"))  # labelled by the classifier since D74
    assert reply == templates.ticket_status(ticket_id, refund=True)


# --- 4. the open question is not dropped ---------------------------------------------

async def test_an_apology_repeats_the_question_kindly():
    deps = make_deps(C("refund_request", **MAYA), C("other"), C("refund_request", amount_usd=30))
    question = text(await turn(deps))
    reply = text(await turn(deps, message="I'm sorry I'm not good with computers"))
    assert reply == f"{templates.NO_NEED_TO_APOLOGISE} {question}"
    assert within_policy(await turn(deps))


async def test_thanks_while_details_are_needed_repeats_what_is_needed():
    deps = make_deps(C("refund_request"), C("other"))
    await turn(deps)
    assert text(await turn(deps, message="thank you")) == f"{templates.YOURE_WELCOME_LEAD} {templates.ASK_IDENTITY}"


async def test_apologies_never_count_as_a_loop():
    deps = make_deps(C("refund_request"), *[C("other")] * 4)
    await turn(deps)
    for _ in range(4):
        events = await turn(deps, message="sorry")
    assert escalation(events) is None


async def test_did_that_work_right_after_verifying_says_yes():
    deps = make_deps(C("provide_identity", **MAYA), C("other"))
    await turn(deps)
    assert text(await turn(deps, message="did that work?")) == templates.VERIFIED_FOLLOW_UP


# --- 5. phone questions get an answer ------------------------------------------------

async def test_asking_for_a_phone_number_before_any_ticket():
    deps = make_deps(C("policy_question"))
    events = await turn(deps, message="what is your phone number I would rather ring you")
    assert text(events) == templates.NO_PHONE_LINE and escalation(events) is None


async def test_when_will_they_call_says_where_the_reply_comes_and_does_not_loop():
    deps = make_deps(C("wants_human"), C("other"), C("other"), C("other"))
    ticket_id = escalation(await turn(deps)).ticket_id
    for _ in range(3):
        reply = text(await turn(deps, message="when will they call me"))
    assert reply == templates.reply_channel(ticket_id, emailed=False)
    assert "keep this page open" in reply and "email" not in reply


async def test_a_verified_refund_ticket_also_mentions_email():
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA), C("other"))
    ticket_id = escalation(await turn(deps)).ticket_id
    reply = text(await turn(deps, message="will someone phone me about it"))
    assert reply == templates.reply_channel(ticket_id, emailed=True) and "email" in reply


# --- 6. plain words -------------------------------------------------------------------

def test_step_labels_use_everyday_words():
    jargon = ("Tier", "Knowledge Base", "policy limits")
    assert not [label for label in STATUS_LABELS.values() if any(j in label for j in jargon)]


async def test_dates_are_written_out_and_still_match_when_repeated_back():
    deps = make_deps(C("refund_request", **MAYA), C("refund_request", amount_usd=30, charge_ref="November 5, 2026"))
    question = text(await turn(deps))
    assert "November 5, 2026" in question and "2026-11-05" not in question
    assert within_policy(await turn(deps))


def test_written_out_dates_match_a_charge():
    charges = [{"charge_id": "ch_1", "invoice_id": "in_1", "invoice_period": "2026-11", "billed_at": "2026-11-05"}]
    assert match_charge("November 5, 2026", charges) == charges[0]


def test_the_answer_prompt_asks_for_plain_words():
    assert "plain" in templates.RESPOND_SYSTEM and "the assistant" in templates.RESPOND_SYSTEM


async def test_enterprise_customers_asking_to_phone_are_pointed_to_their_account_manager():
    deps = make_deps(C("provide_identity", **DEV), C("policy_question"))
    await turn(deps)
    reply = text(await turn(deps, message="can I phone someone"))
    assert reply == f"{templates.NO_PHONE_LINE} {templates.ENTERPRISE_MANAGER}"


# --- second persona run ---------------------------------------------------------------

LEE = {"email": "lee@example.com", "last4": "5150"}


async def test_requests_without_a_question_mark_are_looked_up():
    for message in ("can you send me a cheque in the post instead", "my screen just goes all white when I try to log in"):
        deps = make_deps(C("other"), C("other", search_query=message))
        await turn(deps, message="hi")
        events = await turn(deps, message=message)
        assert "retrieve_policy" in tools(events), message


async def test_short_small_talk_still_gets_a_short_reply():
    deps = make_deps(C("other"), C("other"))
    await turn(deps, message="hi")
    assert text(await turn(deps, message="ok")) == templates.ANYTHING_ELSE


async def test_did_that_work_without_a_question_mark_after_verifying():
    deps = make_deps(C("provide_identity", **MAYA), C("other"))
    await turn(deps)
    assert text(await turn(deps, message="did that work")) == templates.VERIFIED_FOLLOW_UP


async def test_money_question_with_a_refund_ticket_open_gets_the_ticket_status():  # still reads the ledger (M1)
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA), C("refund_status"))
    ticket_id = escalation(await turn(deps)).ticket_id
    events = await turn(deps, message="so am I getting my money or not?")
    assert text(events) == templates.ticket_status(ticket_id, refund=True)
    assert "get_refund_status" in tools(events) and escalation(events) is None


async def test_money_question_with_nothing_filed_says_so_plainly():
    deps = make_deps(C("refund_status", **LEE))
    events = await turn(deps, message="will I get my money back")
    assert text(events) == templates.NO_REFUND_YET and escalation(events) is None


async def test_an_email_the_classifier_could_not_read_is_questioned():
    deps = make_deps(C("refund_request"), C("provide_identity"))
    await turn(deps)
    assert text(await turn(deps, message="maya@example,com")) == templates.EMAIL_INVALID


def test_fact_names_in_brackets_are_not_shown_as_citations():
    from app.agent.guardrails import normalize_citations
    assert normalize_citations("Two charges of $87.00 [charges]. Policy [refunds:4:0].") == \
        "Two charges of $87.00. Policy [refunds:4:0]."


def test_the_answer_prompt_says_to_turn_the_assistant_into_i():
    assert 'excerpts call you "the assistant"' in templates.RESPOND_SYSTEM


# --- third persona run ----------------------------------------------------------------

def test_offers_to_do_what_the_agent_cannot_are_blocked():
    for offer in ("I can send you a password reset link [troubleshooting:0:0].",
                  "I will email you the invoice [refunds:1:0].",
                  "I'll call you tomorrow [escalation:4:0]."):
        assert not promise_gate(offer).passed, offer
    for fine in ("I can help with that [refunds:1:0].", "Reset links expire after 30 minutes [troubleshooting:0:0]."):
        assert promise_gate(fine).passed, fine


def test_the_answer_prompt_says_what_the_agent_cannot_do_and_when_to_ask_for_details():
    assert "cannot send emails, links or password resets" in templates.RESPOND_SYSTEM
    assert "Never ask for the customer's email address" in templates.RESPOND_SYSTEM  # code asks since D75
