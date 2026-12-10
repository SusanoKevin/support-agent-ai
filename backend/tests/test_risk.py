"""Impostor signals hold a refund request for Account Security, and the account holder hears about every
request (log D38, D39).

Code scores the signals; the model only labels pressure. No test calls Gemini or the database.
"""

from dataclasses import replace

from app.agent import templates
from app.agent.risk import HOLD_SCORE, assess_risk
from app.tools.base import ToolError
from tests.test_orchestrator import (
    C, DEV, MAYA, agent_refunds, escalation, make_deps, text, tool, tools, turn, within_policy,
)


def _risk(**fired: bool) -> dict:
    signals = {"several_accounts_tried": False, "new_device": False, "refund_right_after_verify": False,
               "pressure_language": False, **fired}
    return assess_risk(**signals).data


# --- scoring ----------------------------------------------------------------

def test_no_signals_lets_the_refund_through():
    assert _risk() == {"score": 0, "hold_at": HOLD_SCORE, "signals": [], "hold": False}


def test_trying_several_real_accounts_holds_on_its_own():
    assert _risk(several_accounts_tried=True)["hold"]


def test_two_weak_signals_do_not_hold():
    # A second reviewer on a new network who asks for a refund straight away is normal, not fraud.
    assert not _risk(new_device=True, refund_right_after_verify=True)["hold"]


def test_all_three_weak_signals_hold():
    risk = _risk(new_device=True, refund_right_after_verify=True, pressure_language=True)
    assert risk["hold"] and risk["signals"] == ["new_device", "refund_right_after_verify", "pressure_language"]


# --- through the agent ------------------------------------------------------

async def test_normal_refund_request_is_checked_then_the_account_holder_is_told():
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA))
    events = await turn(deps)
    assert tools(events) == ["verify_account", "retrieve_policy", "lookup_charges", "assess_risk",
                             "check_refund_policy", "create_ticket", "notify_account_holder"]
    assert tool(events, "assess_risk").output["signals"] == ["refund_right_after_verify"]
    [notice] = deps.outbox.for_user("u_1001")
    assert notice.to == "maya@example.com" and notice.kind == "request_filed"
    assert escalation(events).ticket_id in notice.body
    assert "wasn't you" in notice.body


async def test_impostor_who_tries_another_account_first_is_held_for_review():
    deps = make_deps(C("refund_request", amount_usd=30, email=DEV["email"], last4="0000"),
                     C("provide_identity", **MAYA))
    await turn(deps, message="refund $30, dev@example.com 0000")
    events = await turn(deps, message="sorry, maya@example.com 4242")
    esc = escalation(events)
    assert (esc.reason, esc.priority) == ("risk_review", "high")
    assert deps.tickets.get(esc.ticket_id).team == "account_security"
    assert "check_refund_policy" not in tools(events)
    assert agent_refunds(deps) == []
    assert text(events).startswith(templates.ESCALATION_LEAD["risk_review"])
    # The real Maya is told, with the ticket, and the account that was only tried is not.
    [notice] = deps.outbox.for_user("u_1001")
    assert notice.kind == "refund_held" and esc.ticket_id in notice.body
    assert deps.outbox.for_user("u_1002") == ()
    assert deps.tickets.get(esc.ticket_id).packet["records_checked"]["risk"]["signals"] == [
        "several_accounts_tried", "refund_right_after_verify"]


async def test_typo_in_an_email_that_is_no_account_is_not_a_signal():
    deps = make_deps(C("provide_identity", email="maya@exmaple.com", last4="4242"),
                     C("refund_request", amount_usd=30, **MAYA))
    await turn(deps)
    events = await turn(deps)
    assert within_policy(events)
    assert "several_accounts_tried" not in tool(events, "assess_risk").output["signals"]


async def test_new_device_with_pressure_and_a_fast_refund_is_held():
    deps = make_deps(C("provide_identity", **MAYA),
                     C("refund_request", amount_usd=30, pressure=True, **MAYA))
    await turn(deps, sid="session-home", ip="203.0.113.7")
    events = await turn(deps, sid="session-away", ip="198.51.100.9")
    assert escalation(events).reason == "risk_review"
    assert tool(events, "assess_risk").output["signals"] == [
        "new_device", "refund_right_after_verify", "pressure_language"]


async def test_a_device_the_account_used_before_is_not_new():
    deps = make_deps(C("provide_identity", **MAYA),
                     C("refund_request", amount_usd=30, pressure=True, **MAYA))
    await turn(deps, sid="session-home", ip="203.0.113.7")
    events = await turn(deps, sid="session-again", ip="203.0.113.7")
    assert within_policy(events)
    assert "new_device" not in tool(events, "assess_risk").output["signals"]


async def test_first_verification_ever_is_not_a_new_device():
    # With no history there is nothing to compare against, so there is no signal either way.
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA))
    events = await turn(deps, ip="203.0.113.7")
    assert "new_device" not in tool(events, "assess_risk").output["signals"]


async def test_refund_asked_later_in_the_conversation_is_not_a_fast_refund():
    deps = make_deps(C("provide_identity", **MAYA), C("policy_question"), C("refund_request", amount_usd=30))
    for _ in range(2):
        await turn(deps)
    events = await turn(deps)
    assert tool(events, "assess_risk").output["signals"] == []


class FailingOutbox:
    def add(self, notice) -> None:
        raise ToolError("Mail provider unavailable", retryable=False)

    def for_user(self, user_id: str) -> tuple:
        return ()


async def test_a_failed_notice_never_hides_a_filed_request():  # same rule as B1
    deps = replace(make_deps(C("refund_request", amount_usd=30, **MAYA)), outbox=FailingOutbox())
    events = await turn(deps)
    ticket_id = escalation(events).ticket_id
    assert text(events) == templates.refund_request_filed(30.0, "in_m1", ticket_id, existing=False)
    assert not tool(events, "notify_account_holder").ok


async def test_the_answer_model_never_sees_the_risk_signals():
    # A declined refund is explained by the model; an impostor must not learn what to avoid.
    deps = make_deps(C("refund_request", amount_usd=500, pressure=True, **MAYA))
    events = await turn(deps)
    assert tool(events, "check_refund_policy").output["reason"] == "over_remaining_amount"
    assert deps.llm.prompts and all("pressure_language" not in p and "hold_at" not in p for p in deps.llm.prompts)


# --- a verified session that names someone else ---------------------------

async def test_trying_another_identity_after_verifying_is_refused_and_holds_later_refunds():
    deps = make_deps(C("provide_identity", **MAYA), C("provide_identity", **DEV),
                     C("refund_request", amount_usd=30))
    await turn(deps)
    switch = await turn(deps)
    assert text(switch) == templates.LINKED_TO_ANOTHER_ACCOUNT
    assert tools(switch) == []  # Dev's digits are never checked, so the session cannot guess them
    refund = await turn(deps)
    assert escalation(refund).reason == "risk_review"
    assert "several_accounts_tried" in deps.tickets.get(escalation(refund).ticket_id).packet[
        "records_checked"]["risk"]["signals"]


async def test_an_email_with_no_account_gets_the_same_reply_but_is_no_signal():
    # Same words either way, so the reply does not reveal which emails have accounts.
    deps = make_deps(C("provide_identity", **MAYA), C("provide_identity", email="nobody@example.com", last4="1234"),
                     C("refund_request", amount_usd=30))
    await turn(deps)
    switch = await turn(deps)
    assert text(switch) == templates.LINKED_TO_ANOTHER_ACCOUNT
    refund = await turn(deps)
    assert within_policy(refund)


async def test_refund_naming_another_account_is_not_run_on_the_verified_one():
    deps = make_deps(C("provide_identity", **MAYA), C("refund_request", amount_usd=30, **DEV))
    await turn(deps)
    events = await turn(deps)
    assert text(events) == templates.LINKED_TO_ANOTHER_ACCOUNT
    assert "check_refund_policy" not in tools(events)
    assert agent_refunds(deps) == []


async def test_repeating_your_own_details_still_says_already_verified():
    deps = make_deps(C("provide_identity", **MAYA), C("provide_identity", email="MAYA@example.com ", last4="4242"))
    await turn(deps)
    again = await turn(deps)
    assert text(again) == templates.ALREADY_VERIFIED
