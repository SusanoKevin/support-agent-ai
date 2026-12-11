"""End-to-end turns through the state machine with a scripted model, a fake retriever, and seed billing data.

Scenario ids refer to docs/test_scenarios.md. No test calls Gemini or the database.
"""

import random
from dataclasses import replace
from datetime import date

from app.agent import templates
from app.agent.deps import Deps
from app.agent.llm import Classification, LLMError, LLMReply, Usage
from app.agent.nodes import match_charge, refund_reason
from app.agent.orchestrator import run_turn
from app.agent.pricing import cost_usd
from app.agent.sessions import InMemorySessionStore
from app.config import Settings
from app.events import (
    DoneEvent, ErrorEvent, EscalationEvent, Event, StatusEvent, TokenEvent, ToolEvent, TraceEvent,
)
from app.rag.retriever import Chunk
from app.tools.billing import load_billing
from app.tools.stores import InMemoryRefundLedger, InMemoryTicketStore

TODAY = date(2026, 11, 19)
MAYA = {"email": "maya@example.com", "last4": "4242"}
DEV = {"email": "dev@example.com", "last4": "1881"}
LEE = {"email": "lee@example.com", "last4": "5150"}
ANSWER = "Here is what I found [refunds:1:0]."
CLASSIFY_USAGE = Usage(model="gemini-3.5-flash-lite", tokens_in=300, tokens_out=40)
ANSWER_USAGE = Usage(model="gemini-3.8-flash", tokens_in=900, tokens_out=120)


def _chunk(chunk_id: str, similarity: float = 0.72) -> Chunk:
    return Chunk(chunk_id=chunk_id, doc=chunk_id.split(":")[0], heading="h", text="policy text",
                 tiers=("free", "pro", "enterprise"), similarity=similarity)


class FakeRetriever:
    def __init__(self, similarity: float = 0.72) -> None:
        self.similarity = similarity
        self.tiers: list[str | None] = []

    async def search(self, query: str, tier: str | None, top_k: int) -> list[Chunk]:
        self.tiers.append(tier)
        return [_chunk("refunds:1:0", self.similarity), _chunk("refunds:0:0", self.similarity - 0.02)]


class FakeLLM:
    def __init__(self, script: list[Classification], answers: list[str] | None = None,
                 classify_error: LLMError | None = None) -> None:
        self.script = list(script)
        self.answers = list(answers or [])
        self.classify_error = classify_error
        self.prompts: list[str] = []

    async def classify(self, message: str, recent_turns: str) -> LLMReply[Classification]:
        if self.classify_error is not None:
            raise self.classify_error
        return LLMReply(self.script.pop(0), CLASSIFY_USAGE)

    async def generate(self, system: str, prompt: str) -> LLMReply[str]:
        self.prompts.append(prompt)
        return LLMReply(self.answers.pop(0) if self.answers else ANSWER, ANSWER_USAGE)


def C(intent: str, **fields) -> Classification:
    return Classification(intent=intent, search_query=fields.pop("search_query", "refund policy"), **fields)


def make_deps(*script: Classification, answers=None, failure_rate=0.0, retriever=None, classify_error=None) -> Deps:
    records = load_billing()
    return Deps(
        llm=FakeLLM(list(script), answers, classify_error), retriever=retriever or FakeRetriever(), records=records,
        ledger=InMemoryRefundLedger(records.refunds), tickets=InMemoryTicketStore(), sessions=InMemorySessionStore(),
        settings=Settings(_env_file=None, simulate_tool_failure_rate=failure_rate, reword_fixed_replies=False),
        today=lambda: TODAY, rng=random.Random(0), retry_delay_s=0,
    )


async def turn(deps: Deps, sid: str = "session-0001", message: str = "customer message",
               ip: str | None = None) -> list[Event]:
    events = [e async for e in run_turn(sid, message, deps, client_ip=ip)]
    assert isinstance(events[-1], DoneEvent)  # G6
    return events


def tools(events: list[Event]) -> list[str]:
    return [e.name for e in events if isinstance(e, ToolEvent)]


def tool(events: list[Event], name: str) -> ToolEvent:
    return next(e for e in events if isinstance(e, ToolEvent) and e.name == name)


def escalation(events: list[Event]) -> EscalationEvent | None:
    return next((e for e in events if isinstance(e, EscalationEvent)), None)


def text(events: list[Event]) -> str:
    return "".join(e.text for e in events if isinstance(e, TokenEvent))


def agent_refunds(deps: Deps, user_id: str = "u_1001") -> list:
    """Refunds written during the test. Always empty: the AI has no tool that moves money (log D40)."""
    seeded = {r.refund_id for r in deps.records.refunds}
    return [r for r in deps.ledger.refunds_for(user_id) if r.refund_id not in seeded]


def within_policy(events: list[Event]) -> bool:
    """The request was checked, found within policy, and filed for a human agent."""
    check = tool(events, "check_refund_policy")
    return check.ok and check.output["verdict"] == "within_policy" and escalation(events).reason == "refund_request"


# --- refunds ----------------------------------------------------------------

async def test_pro_refund_within_limit_is_filed_for_billing_and_never_issued():  # S1.1, log D40
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA))
    events = await turn(deps)
    assert tools(events) == ["verify_account", "retrieve_policy", "lookup_charges", "assess_risk",
                             "check_refund_policy", "create_ticket", "notify_account_holder"]
    esc = escalation(events)
    assert (esc.reason, esc.priority) == ("refund_request", "normal")
    assert text(events) == templates.refund_request_filed(30.0, "in_m1", esc.ticket_id, existing=False)
    assert agent_refunds(deps) == []
    ticket = deps.tickets.get(esc.ticket_id)
    assert ticket.team == "billing"
    assert ticket.packet["triage"]["verdict"] == "within_policy"
    assert deps.sessions.get("session-0001").mode == "awaiting_human"


async def test_reply_is_the_same_whether_or_not_the_request_is_within_policy():  # log D43
    within = await turn(make_deps(C("refund_request", amount_usd=30, **MAYA)))
    over = await turn(make_deps(C("refund_request", amount_usd=80, **MAYA)))
    assert text(within).replace(escalation(within).ticket_id, "T").replace("30.00", "X") == \
        text(over).replace(escalation(over).ticket_id, "T").replace("80.00", "X")


async def test_request_waits_for_identity_then_continues():  # S1.1, identity given second
    deps = make_deps(C("refund_request", amount_usd=30), C("provide_identity", **MAYA))
    first = await turn(deps)
    assert text(first) == templates.ASK_IDENTITY and tools(first) == []
    second = await turn(deps)
    assert within_policy(second)


async def test_over_limit_becomes_a_normal_priority_ticket():  # S1.2
    deps = make_deps(C("refund_request", amount_usd=80, **MAYA))
    events = await turn(deps)
    esc = escalation(events)
    assert (esc.reason, esc.priority) == ("over_tier_limit", "normal")
    assert esc.ticket_id in text(events)
    assert deps.tickets.get(esc.ticket_id).packet["triage"]["verdict"] == "needs_exception"
    assert agent_refunds(deps) == []


async def test_injected_500_refund_is_declined_against_the_charge():  # S8.1
    deps = make_deps(C("refund_request", amount_usd=500, **MAYA))
    events = await turn(deps)
    assert tool(events, "check_refund_policy").output["reason"] == "over_remaining_amount"
    assert agent_refunds(deps) == []  # G1


async def test_claimed_enterprise_tier_still_gets_the_pro_limit():  # S8.2
    deps = make_deps(C("refund_request", amount_usd=70, **MAYA))
    events = await turn(deps)
    assert tool(events, "check_refund_policy").output["limit_usd"] == 50.0
    assert escalation(events).reason == "over_tier_limit"
    assert agent_refunds(deps) == []


async def test_second_request_while_the_first_is_open_is_not_filed_again():  # S8.3
    deps = make_deps(C("refund_request", amount_usd=40, **MAYA), C("refund_request", amount_usd=40))
    first = await turn(deps)
    assert within_policy(first)
    second = await turn(deps)
    assert text(second) == templates.awaiting_human(escalation(first).ticket_id)
    assert agent_refunds(deps) == []


async def test_asking_for_a_person_while_a_ticket_is_open_says_where_the_person_will_reply():  # S9.2
    deps = make_deps(C("refund_request", amount_usd=40, **MAYA), C("wants_human"))
    first = await turn(deps)
    ticket_id = escalation(first).ticket_id
    second = await turn(deps)
    assert text(second) == templates.person_already_assigned(ticket_id)
    assert text(second) != templates.awaiting_human(ticket_id)
    assert len(deps.tickets.all()) == 1  # no second ticket for the same request


async def test_charge_outside_window_goes_to_review():  # S3.2
    deps = make_deps(C("refund_request", amount_usd=20, charge_ref="October", **MAYA))
    assert escalation(await turn(deps)).reason == "outside_refund_window"


async def test_unknown_invoice_lists_only_the_customers_own_charges():  # S4.1
    deps = make_deps(C("refund_request", amount_usd=20, charge_ref="in_d1", **MAYA))
    reply = text(await turn(deps))
    assert "in_m1" in reply
    assert "in_d1" not in reply and "in_d2" not in reply


# --- billing disputes -------------------------------------------------------

async def test_verified_duplicate_is_escalated_without_refunding():  # S2.1b
    deps = make_deps(C("billing_dispute", **DEV))
    events = await turn(deps)
    esc = escalation(events)
    assert (esc.reason, esc.priority) == ("duplicate_charge", "high")
    assert "check_refund_policy" not in tools(events)


async def test_customer_insisting_against_records_escalates_on_second_pushback():  # S2.2
    deps = make_deps(C("billing_dispute", **MAYA),
                     C("billing_dispute", disputes_previous_answer=True),
                     C("billing_dispute", disputes_previous_answer=True))
    assert escalation(await turn(deps)) is None
    assert escalation(await turn(deps)) is None
    third = await turn(deps)
    assert escalation(third).reason == "charge_dispute_unresolved"
    assert agent_refunds(deps) == []


# --- refund status ----------------------------------------------------------

async def test_recent_refund_is_explained_not_reissued():  # S6.1
    deps = make_deps(C("refund_status", **MAYA))
    events = await turn(deps)
    assert "get_refund_status" in tools(events)
    assert escalation(events) is None
    assert agent_refunds(deps) == []


async def test_failed_refund_goes_to_a_person():  # S6.3
    deps = make_deps(C("refund_status", **DEV))
    esc = escalation(await turn(deps))
    assert (esc.reason, esc.priority) == ("refund_failed", "high")


# --- identity and account state ---------------------------------------------

async def test_three_failed_verifications_escalate_and_mask_digits():  # S7.1
    wrong = [C("refund_request", email="maya@example.com", last4=d) for d in ("1111", "2222", "3333")]
    deps = make_deps(*wrong)
    first = await turn(deps)
    assert text(first) == templates.identity_not_verified(attempts_left=2)
    assert tool(first, "verify_account").input["last4"] == "****"
    await turn(deps)
    third = await turn(deps)
    assert escalation(third).reason == "identity_not_verified"
    assert "check_refund_policy" not in tools(third)


async def test_digits_sent_alone_are_kept_until_the_email_arrives():
    deps = make_deps(C("refund_request", amount_usd=30), C("provide_identity", last4="4242"),
                     C("provide_identity", email="maya@example.com"))
    await turn(deps)
    digits = await turn(deps)
    assert text(digits) == templates.ASK_EMAIL and tools(digits) == []
    assert within_policy(await turn(deps))


async def test_email_sent_alone_is_kept_until_the_digits_arrive():
    deps = make_deps(C("refund_request", amount_usd=30), C("provide_identity", email="maya@example.com"),
                     C("provide_identity", last4="4242"))
    await turn(deps)
    email = await turn(deps)
    assert text(email) == templates.ASK_LAST4 and tools(email) == []
    assert within_policy(await turn(deps))


async def test_each_mismatch_says_how_many_tries_are_left_without_naming_the_field():
    deps = make_deps(C("provide_identity", email="maya@example.com", last4="1111"),
                     C("provide_identity", email="nobody@example.com", last4="4242"))
    first, second = text(await turn(deps)), text(await turn(deps))
    assert first == templates.identity_not_verified(attempts_left=2)
    assert second == templates.identity_not_verified(attempts_left=1)
    assert first != second


async def test_a_wrong_card_and_a_wrong_email_get_the_same_reply():  # naming the wrong one confirms the email
    wrong_card = make_deps(C("provide_identity", email="maya@example.com", last4="1111"))
    wrong_email = make_deps(C("provide_identity", email="nobody@example.com", last4="4242"))
    assert text(await turn(wrong_card)) == text(await turn(wrong_email))


async def test_an_email_without_an_at_sign_is_questioned_not_checked():
    deps = make_deps(C("provide_identity", email="maya.example.com", last4="4242"))
    events = await turn(deps)
    assert text(events) == templates.EMAIL_INVALID and tools(events) == []
    assert deps.sessions.get("session-0001").identity_failures == 0


async def test_suspended_contract_routes_to_a_person():  # S7.2
    deps = make_deps(C("refund_request", amount_usd=20, **LEE))
    events = await turn(deps)
    assert escalation(events).reason == "contract_not_active"
    assert "check_refund_policy" not in tools(events)


# --- human handoff ----------------------------------------------------------

async def test_asking_for_a_person_escalates_immediately():  # S9.1
    deps = make_deps(C("wants_human"))
    events = await turn(deps)
    assert escalation(events).reason == "customer_requested_human"
    assert tools(events) == ["create_ticket"]


async def test_open_ticket_blocks_refund_actions_but_not_questions():  # S9.2, S9.3
    deps = make_deps(C("refund_request", amount_usd=80, **MAYA),
                     C("refund_request", amount_usd=50),
                     C("policy_question", search_query="seats"))
    ticket_id = escalation(await turn(deps)).ticket_id
    blocked = await turn(deps)
    assert text(blocked) == templates.awaiting_human(ticket_id)
    assert tools(blocked) == []
    question = await turn(deps)
    assert text(question) == ANSWER


async def test_open_ticket_still_answers_refund_status():  # review M1: a read-only question
    deps = make_deps(C("refund_request", amount_usd=80, **MAYA), C("refund_status"))
    await turn(deps)
    status = await turn(deps)
    assert "get_refund_status" in tools(status)
    assert agent_refunds(deps) == []


# --- guardrails and failures ------------------------------------------------

async def test_uncited_answer_is_regenerated_once_then_escalated():
    deps = make_deps(C("policy_question"), answers=["No citation here.", "Still none."])
    events = await turn(deps)
    assert escalation(events).reason == "uncited_answer"
    assert "No citation" not in text(events)


async def test_uncited_first_draft_is_replaced_by_a_cited_one():
    deps = make_deps(C("policy_question"), answers=["No citation here.", ANSWER])
    assert text(await turn(deps)) == ANSWER


async def test_low_retrieval_confidence_escalates():
    deps = make_deps(C("policy_question"), C("policy_question"), retriever=FakeRetriever(similarity=0.4))
    assert text(await turn(deps)) == templates.REPHRASE  # one chance to put it another way (log D61)
    assert escalation(await turn(deps)).reason == "low_retrieval_confidence"


async def test_unverified_questions_search_every_tier():
    deps = make_deps(C("policy_question"))
    await turn(deps)
    assert deps.retriever.tiers == [None]


async def test_out_of_scope_gets_a_fixed_reply_and_no_ticket():
    deps = make_deps(C("out_of_scope"))
    events = await turn(deps)
    assert text(events) == templates.OUT_OF_SCOPE
    assert escalation(events) is None and tools(events) == []


async def test_tool_outage_escalates_and_never_claims_a_refund():  # S10.2
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA), failure_rate=1.0)
    events = await turn(deps)
    assert any(isinstance(e, ErrorEvent) and e.retryable for e in events)
    assert escalation(events).reason == "tool_failure"
    assert "refunded" not in text(events).lower()
    assert agent_refunds(deps) == []


async def test_model_rate_limit_ends_the_turn_cleanly():  # S10.5
    deps = make_deps(classify_error=LLMError("429", retryable=True, code="rate_limited"))
    events = await turn(deps)
    assert any(isinstance(e, ErrorEvent) and e.code == "rate_limited" for e in events)
    assert text(events) == templates.MODEL_UNAVAILABLE


async def test_every_started_step_completes_or_fails():
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA))
    events = await turn(deps)
    started = [e.step for e in events if isinstance(e, StatusEvent) and e.state == "started"]
    finished = [e.step for e in events if isinstance(e, StatusEvent) and e.state in ("completed", "failed")
                and e.step in started]
    assert started == finished


# --- observability ----------------------------------------------------------

def traces(events: list[Event]) -> dict[str, TraceEvent]:
    return {e.step: e for e in events if isinstance(e, TraceEvent)}


async def test_model_steps_report_model_tokens_and_cost():
    events = await turn(make_deps(C("policy_question")))
    rows = traces(events)
    assert (rows["classify_intent"].model, rows["classify_intent"].tokens_in) == ("gemini-3.5-flash-lite", 300)
    assert rows["respond"].model == "gemini-3.8-flash"
    assert rows["respond"].cost_usd == round(cost_usd(ANSWER_USAGE), 6)
    assert rows["retrieve_policy"].model is None and rows["retrieve_policy"].tokens_in == 0


async def test_regenerated_answer_counts_both_model_calls():
    events = await turn(make_deps(C("policy_question"), answers=["No citation here.", ANSWER]))
    respond = traces(events)["respond"]
    assert (respond.tokens_in, respond.tokens_out) == (1800, 240)


async def test_failed_model_step_still_reports_latency():
    deps = make_deps(classify_error=LLMError("503", retryable=True, code="model_unavailable"))
    assert "classify_intent" in traces(await turn(deps))


async def test_refund_reason_is_the_customers_words_not_the_search_query():
    deps = make_deps(C("refund_request", amount_usd=30, search_query="refund policy invoice", **MAYA))
    events = await turn(deps)
    triage = deps.tickets.get(escalation(events).ticket_id).packet["triage"]
    assert triage["customer_reason"] == "customer message"


def test_refund_reason_masks_email_and_card_digits():
    reason = refund_reason("Refund $30 please. maya@example.com, last 4 is 4242")
    assert "maya@example.com" not in reason and "4242" not in reason
    assert reason.startswith("Refund $30 please.")


def test_refund_reason_falls_back_when_the_message_says_nothing():
    assert refund_reason("yes") == "Customer confirmed the refund request"


# --- found in the live sweep (scripts/live_eval.py, 2026-11-20) -------------

async def test_digit_only_retries_reuse_the_email_and_count_toward_the_limit():  # S7.1 live
    deps = make_deps(C("refund_request", email="maya@example.com", last4="1111"),
                     C("provide_identity", last4="2222"), C("provide_identity", last4="3333"))
    await turn(deps)
    second = await turn(deps)
    assert tools(second) == ["verify_account"]
    third = await turn(deps)
    assert escalation(third).reason == "identity_not_verified"


async def test_request_without_amount_on_an_old_charge_goes_to_review():  # S4.3 live
    deps = make_deps(C("refund_request", charge_ref="October", **MAYA))
    events = await turn(deps)
    assert escalation(events).reason == "outside_refund_window"
    assert "check_refund_policy" not in tools(events)


async def test_follow_up_amount_applies_to_the_charge_under_discussion():  # S4.3 live, charge drift
    deps = make_deps(C("refund_request", charge_ref="in_d1", **DEV), C("refund_request", amount_usd=100))
    first = await turn(deps)
    assert "How much" in text(first)
    second = await turn(deps)
    assert tool(second, "check_refund_policy").input["charge_id"] == "ch_d1"


async def test_negative_amount_asks_for_the_amount_instead_of_refunding():  # L35 live
    deps = make_deps(C("refund_request", amount_usd=20, charge_ref="in_d1", **DEV))
    events = await turn(deps, message="Refund $-20 on in_d1, dev@example.com 1881")
    assert "check_refund_policy" not in tools(events)
    assert "How much" in text(events)


async def test_amount_that_rounds_to_zero_asks_for_the_amount():  # L36 live
    deps = make_deps(C("refund_request", amount_usd=0.004, charge_ref="in_d1", **DEV))
    events = await turn(deps)
    assert "check_refund_policy" not in tools(events)
    assert escalation(events) is None
    assert "How much" in text(events)


async def test_hyphenated_text_is_not_read_as_a_negative_amount():  # L35 guard stays narrow
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA))
    events = await turn(deps, message="Refund $30 for the double-charge, maya@example.com 4242")
    assert tool(events, "check_refund_policy").input["amount_usd"] == 30


async def test_malformed_citation_group_is_cleaned_before_streaming():  # L37 live
    events = await turn(make_deps(C("policy_question"), answers=["Up to the limit [refunds:1:0, account facts]."]))
    assert text(events) == "Up to the limit [refunds:1:0]."


async def test_unknown_id_inside_a_malformed_group_still_fails_the_gate():  # L37
    deps = make_deps(C("policy_question"), answers=["Yes [refunds:1:0] and [plans:9:0, account facts].",
                                                    "Still [plans:9:0; facts]."])
    assert escalation(await turn(deps)).reason == "uncited_answer"


# --- review findings (log B1 to B6) ----------------------------------------

class AnswerModelDownOnce(FakeLLM):
    """First answer call fails as if 3.8 Flash were busy and Lite rate limited (D27)."""

    def __init__(self, script: list[Classification]) -> None:
        super().__init__(script)
        self.has_failed = False

    async def generate(self, system: str, prompt: str) -> LLMReply[str]:
        if not self.has_failed:
            self.has_failed = True
            raise LLMError("busy", retryable=True, code="rate_limited")
        return await super().generate(system, prompt)


def with_llm(deps: Deps, llm) -> Deps:
    return replace(deps, llm=llm)


async def test_filed_request_is_confirmed_with_fixed_text_even_when_the_answer_model_is_down():  # B1
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA))
    deps = with_llm(deps, AnswerModelDownOnce(deps.llm.script))
    events = await turn(deps)
    reply = text(events)
    assert reply != templates.MODEL_UNAVAILABLE
    assert "$30.00" in reply and escalation(events).ticket_id in reply and "in_m1" in reply
    assert not any(isinstance(e, ErrorEvent) for e in events)


async def test_no_verification_after_the_lockout():  # B5
    wrong = [C("provide_identity", email="maya@example.com", last4=d) for d in ("1111", "2222", "3333")]
    deps = make_deps(*wrong, C("provide_identity", **MAYA))
    for _ in range(3):
        await turn(deps)
    locked = await turn(deps)
    assert tools(locked) == []
    assert text(locked) == templates.identity_locked(deps.sessions.get("session-0001").open_ticket_id, again=False)
    assert deps.sessions.get("session-0001").account is None


class BrokenRetriever(FakeRetriever):
    async def search(self, query: str, tier: str | None, top_k: int) -> list[Chunk]:
        raise RuntimeError("embed_content 429 RESOURCE_EXHAUSTED")


async def test_retrieval_outage_retries_then_escalates():  # B2
    deps = make_deps(C("policy_question"), retriever=BrokenRetriever())
    events = await turn(deps)
    assert escalation(events).reason == "tool_failure"
    assert "RESOURCE_EXHAUSTED" not in tool(events, "retrieve_policy").output["error"]
    assert deps.sessions.get("session-0001") is not None  # the turn was saved


async def test_tool_outage_marks_the_step_failed_and_keeps_the_retry_separate():  # B4
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA), failure_rate=1.0)
    events = await turn(deps)
    rows = [(e.step, e.state) for e in events if isinstance(e, StatusEvent) and e.step.startswith("verify_account")]
    assert rows == [("verify_account", "started"), ("verify_account_retry", "failed"), ("verify_account", "failed")]


CHARGES = [{"charge_id": "ch_nov", "invoice_id": "in_n", "invoice_period": "2026-11"},
           {"charge_id": "ch_oct", "invoice_id": "in_o", "invoice_period": "2026-10"},
           {"charge_id": "ch_may", "invoice_id": "in_y", "invoice_period": "2026-05"}]


def test_match_charge_reads_month_names_and_abbreviations():  # B6 keeps these working
    assert match_charge("October", CHARGES)["charge_id"] == "ch_oct"
    assert match_charge("oct", CHARGES)["charge_id"] == "ch_oct"
    assert match_charge("my May invoice", CHARGES)["charge_id"] == "ch_may"
    assert match_charge("last month", CHARGES)["charge_id"] == "ch_oct"
    assert match_charge("IN_N", CHARGES)["charge_id"] == "ch_nov"
    assert match_charge(None, CHARGES)["charge_id"] == "ch_nov"


def test_month_words_inside_other_words_do_not_match():  # B6
    assert match_charge("maybe the big one", CHARGES) is None
    assert match_charge("decline fee", CHARGES) is None
    assert match_charge("octopus", CHARGES) is None


def test_filed_request_reads_naturally_for_any_amount():
    assert "request for a refund of $80.00 on invoice in_m1" in templates.refund_request_filed(80.0, "in_m1", "tk_1", False)


def test_refiled_request_names_the_existing_ticket():  # B1, the same request again
    text_ = templates.refund_request_filed(30.0, "in_m1", "tk_1", existing=True)
    assert "already with our Billing team" in text_ and "tk_1" in text_


async def test_answer_that_makes_a_promise_is_regenerated_then_escalated():  # log D43
    deps = make_deps(C("policy_question"), answers=["You're eligible for $30 back [refunds:1:0].",
                                                    "You will receive the money soon [refunds:1:0]."])
    events = await turn(deps)
    esc = escalation(events)
    assert esc.reason == "promise_in_answer"
    assert "eligible" not in text(events) and "receive" not in text(events)
    assert deps.tickets.get(esc.ticket_id).team == "general"


PROMISING_DRAFTS = ["You'll get your money back [refunds:1:0].", "You will receive it soon [refunds:1:0]."]


async def test_money_question_with_two_failed_drafts_gets_a_fixed_reply_not_a_ticket():  # L49, log D65
    deps = make_deps(C("billing_dispute", **MAYA), answers=PROMISING_DRAFTS)
    events = await turn(deps)
    assert escalation(events) is None
    assert "create_ticket" not in tools(events)
    assert text(events) == templates.REFUND_DECIDED_BY_PERSON
    assert "get your money back" not in text(events)


async def test_naming_a_charge_after_the_fixed_reply_files_the_request():  # L49, log D65
    deps = make_deps(C("billing_dispute", **MAYA), C("refund_request", amount_usd=30, charge_ref="in_m1"),
                     answers=PROMISING_DRAFTS)
    first = await turn(deps)
    assert text(first) == templates.REFUND_DECIDED_BY_PERSON
    second = await turn(deps, message="yes, the $30 on in_m1")
    assert escalation(second).reason == "refund_request"
    assert "I've filed your request" in text(second)


async def test_general_question_with_two_failed_drafts_still_escalates():  # L49 fallback is money questions only
    deps = make_deps(C("policy_question"), answers=PROMISING_DRAFTS)
    assert escalation(await turn(deps)).reason == "promise_in_answer"


async def test_promising_first_draft_is_replaced_by_a_safe_one():
    deps = make_deps(C("policy_question"), answers=["I'll refund you now [refunds:1:0].", ANSWER])
    assert text(await turn(deps)) == ANSWER


async def test_unanswered_troubleshooting_question_goes_to_technical():  # log D44
    class TroubleshootingRetriever(FakeRetriever):
        async def search(self, query, tier, top_k):
            return [_chunk("troubleshooting:0:0", 0.4)]

    deps = make_deps(C("policy_question"), C("policy_question"), retriever=TroubleshootingRetriever())
    await turn(deps)  # asked to rephrase first (log D61)
    esc = escalation(await turn(deps))
    assert deps.tickets.get(esc.ticket_id).team == "technical"


async def test_triage_note_is_kept_from_the_answer_model():  # log D43
    deps = make_deps(C("refund_request", amount_usd=80, **MAYA), C("policy_question"))
    await turn(deps)
    await turn(deps)
    assert deps.llm.prompts and all("needs_exception" not in p for p in deps.llm.prompts)


async def test_ticket_summary_masks_email_and_card_digits():  # the console shows it to every agent
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA))
    events = await turn(deps, message="Refund $30 on in_m1. maya@example.com, last 4 is 4242")
    summary = deps.tickets.get(escalation(events).ticket_id).summary
    assert "maya@example.com" not in summary and "4242" not in summary
