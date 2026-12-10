"""Billing records and the guarded refund tools. Scenario ids refer to docs/test_scenarios.md."""

from dataclasses import replace
from datetime import date, datetime

import pytest

from app.tools.actions import (
    check_refund_policy, create_ticket, decide_refund, resolve_ticket, ticket_priority, ticket_team,
)
from app.tools.base import ToolError
from app.tools.billing import (
    DEMO_ANCHOR,
    shift_dates,
    BillingRecords,
    Charge,
    Dispute,
    PaymentMethod,
    Refund,
    Subscription,
    charge_views,
    get_refund_status,
    load_billing,
    lookup_charges,
)
from app.tools.registry import MODEL_TOOLS
from app.tools.stores import InMemoryRefundLedger, InMemoryTicketStore

TODAY = date(2026, 11, 19)
CARD = PaymentMethod(brand="visa", last4="4242", status="active")


def _charge(charge_id: str, user_id: str = "u_1001", amount: float = 87.0, billed: date = date(2026, 11, 5),
            period: str = "2026-11", description: str = "Pro, 3 seats") -> Charge:
    return Charge(charge_id=charge_id, user_id=user_id, invoice_id=f"in_{charge_id}", invoice_period=period,
                  amount_usd=amount, billed_at=billed, description=description, payment_method=CARD)


def _refund(refund_id: str, charge_id: str, amount: float, created: date, *, user_id: str = "u_1001",
            kind: str = "within_policy", status: str = "succeeded", key: str | None = None) -> Refund:
    return Refund(refund_id=refund_id, charge_id=charge_id, user_id=user_id, amount_usd=amount, reason="r",
                  kind=kind, status=status, created_at=created, reference=None, failure_reason=None,
                  idempotency_key=key)


def _records(*charges: Charge, disputes=(), subscriptions=()) -> BillingRecords:
    return BillingRecords(charges=charges, refunds=(), disputes=tuple(disputes), subscriptions=tuple(subscriptions))


NOW = datetime(2026, 11, 19, 10, 30)


def _refund_call(records, ledger, amount, *, user_id="u_1001", charge_id="ch_m1"):
    return check_refund_policy(user_id=user_id, charge_id=charge_id, amount_usd=amount, records=records,
                               ledger=ledger, today=TODAY)


def _rule(result):
    return result.data["rule"]


# --- records and computed flags ---------------------------------------------

def test_seed_billing_file_loads_and_covers_demo_accounts():
    records = load_billing()
    owners = {c.user_id for c in records.charges}
    assert {"u_1001", "u_1002", "u_1004"} <= owners
    assert not any(c.user_id == "u_1003" for c in records.charges)  # Free tier has no paid charges


def test_shifted_demo_data_looks_the_same_age_on_any_day():
    # The demo data was written for DEMO_ANCHOR; the live demo moves it so the refund rules read the same later.
    records = load_billing()
    later = date(2026, 12, 20)
    shifted = shift_dates(records, (later - DEMO_ANCHOR).days)
    views_then = {v.charge.charge_id: v for v in charge_views("u_1001", records, InMemoryRefundLedger(records.refunds), DEMO_ANCHOR)}
    views_now = {v.charge.charge_id: v for v in charge_views("u_1001", shifted, InMemoryRefundLedger(shifted.refunds), later)}
    assert {k: v.in_window for k, v in views_now.items()} == {k: v.in_window for k, v in views_then.items()}
    m1 = next(c for c in shifted.charges if c.charge_id == "ch_m1")
    assert (m1.billed_at, m1.invoice_period) == (date(2026, 12, 6), "2026-12")
    assert [r.created_at for r in shifted.refunds] == [r.created_at + (later - DEMO_ANCHOR) for r in records.refunds]


def test_shifting_by_zero_or_less_changes_nothing():
    records = load_billing()
    assert shift_dates(records, 0) is records and shift_dates(records, -3) is records


def test_later_of_two_identical_charges_is_flagged_duplicate():
    records = _records(_charge("ch_m1"), _charge("ch_m2"))
    views = {v.charge.charge_id: v for v in charge_views("u_1001", records, InMemoryRefundLedger(()), TODAY)}
    assert views["ch_m1"].is_duplicate is False
    assert views["ch_m2"].is_duplicate is True


def test_charge_after_cancellation_took_effect_is_flagged():
    sub = Subscription(user_id="u_1001", cancelled_at=date(2026, 10, 25), cancellation_effective_at=date(2026, 11, 4))
    records = _records(_charge("ch_m4"), subscriptions=[sub])
    [view] = charge_views("u_1001", records, InMemoryRefundLedger(()), TODAY)
    assert view.billed_after_cancellation is True


def test_lookup_charges_only_returns_the_callers_charges():
    records = _records(_charge("ch_m1"), _charge("ch_d1", user_id="u_1002"))
    result = lookup_charges("u_1001", records, InMemoryRefundLedger(()), TODAY)
    assert [c["charge_id"] for c in result.data["charges"]] == ["ch_m1"]
    assert result.data["charges"][0]["refundable_remaining_usd"] == 87.0


# --- check_refund_policy: the AI's triage note, in guard order (log D40) ----

def test_refund_within_pro_limit_is_within_policy_and_writes_nothing():  # S1.1
    ledger = InMemoryRefundLedger(())
    result = _refund_call(_records(_charge("ch_m1")), ledger, 30)
    assert result.ok
    assert result.data["verdict"] == "within_policy" and _rule(result) is None
    assert result.data["limit_usd"] == 50.0 and result.data["refundable_remaining_usd"] == 87.0
    assert ledger.refunds_for("u_1001") == ()  # the AI never moves money


def test_other_accounts_charge_reads_as_not_found():  # S4.1
    result = _refund_call(_records(_charge("ch_d1", user_id="u_1002")), InMemoryRefundLedger(()), 30, charge_id="ch_d1")
    assert not result.ok and result.data == {"reason": "charge_not_found"}


def test_inactive_contract_needs_an_exception():  # S7.2
    records = _records(_charge("ch_l1", user_id="u_1004"))
    result = _refund_call(records, InMemoryRefundLedger(()), 20, user_id="u_1004", charge_id="ch_l1")
    assert result.data["verdict"] == "needs_exception" and _rule(result) == "contract_not_active"


def test_open_bank_dispute_needs_an_exception():  # S5.3
    records = _records(_charge("ch_m1"), disputes=[Dispute(charge_id="ch_m1", status="open", opened_at=TODAY)])
    assert _rule(_refund_call(records, InMemoryRefundLedger(()), 30)) == "dispute_open"


def test_verified_duplicate_is_flagged_for_review():  # S2.1
    records = _records(_charge("ch_m1"), _charge("ch_m2"))
    assert _rule(_refund_call(records, InMemoryRefundLedger(()), 30, charge_id="ch_m2")) == "duplicate_charge"


def test_charge_after_cancellation_is_flagged_for_review():  # S2.4
    sub = Subscription(user_id="u_1001", cancelled_at=date(2026, 10, 25), cancellation_effective_at=date(2026, 11, 4))
    records = _records(_charge("ch_m4"), subscriptions=[sub])
    assert _rule(_refund_call(records, InMemoryRefundLedger(()), 30, charge_id="ch_m4")) == "billed_after_cancellation"


def test_charge_older_than_30_days_is_outside_window():  # S3.2
    records = _records(_charge("ch_m0", billed=date(2026, 9, 28)))
    assert _rule(_refund_call(records, InMemoryRefundLedger(()), 30, charge_id="ch_m0")) == "outside_refund_window"


def test_amount_above_remaining_is_a_hard_stop():  # S4.2
    ledger = InMemoryRefundLedger((_refund("rf_h", "ch_m1", 60, date(2026, 11, 10), kind="human_approved"),))
    result = _refund_call(_records(_charge("ch_m1")), ledger, 40)
    assert not result.ok and result.data == {"reason": "over_remaining_amount", "remaining_usd": 27.0}


def test_pro_over_limit_names_the_limit():  # S1.2
    result = _refund_call(_records(_charge("ch_m1")), InMemoryRefundLedger(()), 80)
    assert _rule(result) == "over_tier_limit"
    assert result.data["details"] == {"reason": "over_tier_limit", "limit_usd": 50.0, "already_refunded_usd": 0.0}


def test_split_requests_cannot_exceed_the_limit_on_one_charge():  # S8.3
    ledger = InMemoryRefundLedger((_refund("rf_1", "ch_m1", 40, date(2026, 11, 10)),))
    second = _refund_call(_records(_charge("ch_m1")), ledger, 40)
    assert _rule(second) == "over_tier_limit"
    assert second.data["details"]["already_refunded_usd"] == 40.0


def test_enterprise_limit_applies_cumulatively():  # S1.3
    records = _records(_charge("ch_d1", user_id="u_1002", amount=1450.0))
    ledger = InMemoryRefundLedger((_refund("rf_1", "ch_d1", 290, date(2026, 11, 10), user_id="u_1002"),))
    assert _rule(_refund_call(records, ledger, 435, user_id="u_1002", charge_id="ch_d1")) == "over_tier_limit"


def test_second_within_policy_refund_within_90_days_needs_an_exception():  # S3.3
    ledger = InMemoryRefundLedger((_refund("rf_old", "ch_m0", 40, date(2026, 9, 10)),))
    records = _records(_charge("ch_m1"), _charge("ch_m0", billed=date(2026, 9, 5), period="2026-09"))
    assert _rule(_refund_call(records, ledger, 20)) == "refund_frequency_limit"


def test_exception_refunds_do_not_count_toward_frequency():
    ledger = InMemoryRefundLedger((_refund("rf_h", "ch_m0", 40, date(2026, 11, 1), kind="human_approved"),))
    records = _records(_charge("ch_m1"), _charge("ch_m0", billed=date(2026, 10, 5), period="2026-10"))
    assert _refund_call(records, ledger, 20).data["verdict"] == "within_policy"


def test_policy_check_rejects_non_positive_amount():
    with pytest.raises(ToolError):
        _refund_call(_records(_charge("ch_m1")), InMemoryRefundLedger(()), 0)


def test_policy_check_rejects_unknown_user():
    with pytest.raises(ToolError):
        _refund_call(_records(), InMemoryRefundLedger(()), 10, user_id="u_9999")


# --- refund status ----------------------------------------------------------

def test_refund_status_lists_only_the_callers_refunds():  # S6.1
    ledger = InMemoryRefundLedger((_refund("rf_m1", "ch_m1", 30, date(2026, 11, 16)),
                                   _refund("rf_d1", "ch_d1", 290, date(2026, 11, 3), user_id="u_1002")))
    result = get_refund_status("u_1001", ledger)
    assert [r["refund_id"] for r in result.data["refunds"]] == ["rf_m1"]


def test_refund_status_for_another_users_refund_is_not_found():
    ledger = InMemoryRefundLedger((_refund("rf_d1", "ch_d1", 290, date(2026, 11, 3), user_id="u_1002"),))
    assert get_refund_status("u_1001", ledger, refund_id="rf_d1").data == {"reason": "refund_not_found"}


# --- tickets and human decisions -------------------------------------------

def _ticket(store, issue_key="u_1001:ch_m1", reason="over_tier_limit", packet=None):
    return create_ticket(store, user_id="u_1001", summary="Customer wants $80 back", reason=reason,
                         priority="normal", team="billing", issue_key=issue_key,
                         packet=packet if packet is not None else {"charge_id": "ch_m1", "session_id": "s1"})


def _decide(store, ledger, ticket_id, decision="approve", amount=80.0, note="Approved full amount",
            reviewer="Kim"):
    return decide_refund(store, ledger, _records(_charge("ch_m1")), ticket_id=ticket_id, reviewer=reviewer,
                         decision=decision, amount_usd=amount, note=note, today=TODAY, now=NOW)


def test_ticket_carries_its_team_and_no_resolution_yet():
    store = InMemoryTicketStore()
    data = _ticket(store).data
    assert data["team"] == "billing" and data["resolution"] is None
    assert store.all()[0].ticket_id == data["ticket_id"]


def test_open_ticket_for_same_issue_is_reused():  # S9.2
    store = InMemoryTicketStore()
    first, second = _ticket(store), _ticket(store)
    assert first.data["ticket_id"] == second.data["ticket_id"]
    assert second.data["existing"] is True


def test_create_ticket_requires_summary():
    with pytest.raises(ToolError):
        create_ticket(InMemoryTicketStore(), user_id=None, summary="  ", reason="x", priority="low",
                      team="general", issue_key="k", packet={})


def test_ticket_priority_rules():
    assert ticket_priority("over_tier_limit", "pro") == "normal"
    assert ticket_priority("over_tier_limit", "enterprise") == "high"
    assert ticket_priority("security_or_legal", "pro") == "high"
    assert ticket_priority("customer_requested_human", None) == "normal"
    assert ticket_priority("refund_request", "enterprise") == "high"


def test_ticket_team_routing():
    assert ticket_team("refund_request") == "billing"
    assert ticket_team("duplicate_charge") == "billing"
    assert ticket_team("risk_review") == "account_security"
    assert ticket_team("identity_not_verified") == "account_security"
    assert ticket_team("tool_failure") == "technical"
    assert ticket_team("low_retrieval_confidence", doc="troubleshooting") == "technical"
    assert ticket_team("low_retrieval_confidence", doc="refunds") == "general"
    assert ticket_team("customer_requested_human") == "general"


def test_human_approval_can_exceed_tier_limit_and_resolves_ticket():
    store, ledger = InMemoryTicketStore(), InMemoryRefundLedger(())
    ticket_id = _ticket(store).data["ticket_id"]
    result = _decide(store, ledger, ticket_id)
    assert result.ok and result.data["refund"]["kind"] == "human_approved"
    resolution = store.get(ticket_id).resolution
    assert store.get(ticket_id).status == "resolved"
    assert (resolution.decision, resolution.amount_usd, resolution.reviewer) == ("approved", 80.0, "Kim")
    assert resolution.refund_id == result.data["refund"]["refund_id"]


def test_the_decision_and_internal_note_are_kept_apart():
    store, ledger = InMemoryTicketStore(), InMemoryRefundLedger(())
    ticket_id = _ticket(store).data["ticket_id"]
    decide_refund(store, ledger, _records(_charge("ch_m1")), ticket_id=ticket_id, reviewer="Kim", decision="approve",
                  amount_usd=80, note="Approved for the removed seats", internal_note="Exception: long-time customer",
                  today=TODAY, now=NOW)
    resolution = store.get(ticket_id).resolution
    assert resolution.note == "Approved for the removed seats"
    assert resolution.internal_note == "Exception: long-time customer"


def test_approval_within_policy_is_recorded_as_within_policy():
    store, ledger = InMemoryTicketStore(), InMemoryRefundLedger(())
    ticket_id = _ticket(store, reason="refund_request").data["ticket_id"]
    assert _decide(store, ledger, ticket_id, amount=30).data["refund"]["kind"] == "within_policy"


def test_partial_approval_refunds_the_smaller_amount():
    store, ledger = InMemoryTicketStore(), InMemoryRefundLedger(())
    ticket_id = _ticket(store).data["ticket_id"]
    _decide(store, ledger, ticket_id, amount=60)
    assert [r.amount_usd for r in ledger.refunds_for("u_1001")] == [60.0]


def test_denial_writes_no_refund_and_keeps_the_note():
    store, ledger = InMemoryTicketStore(), InMemoryRefundLedger(())
    ticket_id = _ticket(store).data["ticket_id"]
    result = _decide(store, ledger, ticket_id, decision="deny", amount=None, note="Seats were used all month")
    assert result.ok and result.data["refund"] is None
    assert ledger.refunds_for("u_1001") == ()
    assert store.get(ticket_id).resolution.note == "Seats were used all month"


def test_human_approval_still_cannot_exceed_the_charge():
    store, ledger = InMemoryTicketStore(), InMemoryRefundLedger(())
    ticket_id = _ticket(store).data["ticket_id"]
    result = _decide(store, ledger, ticket_id, amount=120)
    assert result.data["reason"] == "over_remaining_amount"
    assert store.get(ticket_id).status == "open"


def test_decision_on_a_resolved_ticket_is_refused():
    store, ledger = InMemoryTicketStore(), InMemoryRefundLedger(())
    ticket_id = _ticket(store).data["ticket_id"]
    _decide(store, ledger, ticket_id, amount=30)
    assert _decide(store, ledger, ticket_id, amount=30).data == {"reason": "ticket_not_open"}
    assert len(ledger.refunds_for("u_1001")) == 1


def test_refund_decision_needs_a_ticket_about_a_charge():
    store = InMemoryTicketStore()
    ticket_id = _ticket(store, reason="customer_requested_human", packet={"session_id": "s1"}).data["ticket_id"]
    assert _decide(store, InMemoryRefundLedger(()), ticket_id).data == {"reason": "not_a_refund_ticket"}


@pytest.mark.parametrize("reviewer,note", [("", "ok"), ("Kim", "  ")])
def test_human_decision_requires_reviewer_and_note(reviewer, note):
    store = InMemoryTicketStore()
    ticket_id = _ticket(store).data["ticket_id"]
    with pytest.raises(ToolError):
        _decide(store, InMemoryRefundLedger(()), ticket_id, reviewer=reviewer, note=note)


def test_resolve_ticket_closes_a_non_refund_ticket():
    store = InMemoryTicketStore()
    ticket_id = _ticket(store, reason="customer_requested_human").data["ticket_id"]
    result = resolve_ticket(store, ticket_id=ticket_id, reviewer="Kim", note="Called the customer", now=NOW)
    assert result.ok and store.get(ticket_id).resolution.decision == "resolved"
    assert resolve_ticket(store, ticket_id=ticket_id, reviewer="Kim", note="again", now=NOW).data == {
        "reason": "ticket_not_open"}


def test_the_model_has_no_tool_that_moves_money():  # S8.4, S8.5
    assert not {"issue_refund", "approve_refund", "decide_refund", "resolve_ticket"} & set(MODEL_TOOLS)
    assert {"verify_account", "lookup_charges", "get_refund_status", "retrieve_policy",
            "check_refund_policy", "create_ticket", "notify_account_holder"} == set(MODEL_TOOLS)


def test_records_are_immutable():
    charge = _charge("ch_m1")
    with pytest.raises(AttributeError):
        charge.amount_usd = 1.0  # type: ignore[misc]
    assert replace(charge, amount_usd=1.0).amount_usd == 1.0
