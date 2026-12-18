"""Tool 3: the refund policy check, tickets, and the human agent's decisions.

The AI has no tool that moves money (log D40). `check_refund_policy` runs every refund rule
against the records and writes nothing: its verdict is a triage note on the ticket for the human
agent, never an answer to the customer. `decide_refund` and `resolve_ticket` are for human agents
through the handoff API and are not model tools.
"""

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import MappingProxyType
from typing import Any

from app.tools.accounts import Account, Tier, find_account
from app.tools.base import ToolError, ToolResult
from app.tools.billing import BillingRecords, ChargeView, Refund, find_charge_view, refund_as_dict
from app.tools.stores import Priority, RefundLedger, Resolution, Team, Ticket, TicketStore

# Limits apply to the total refunded on one charge, across all requests (D19 rule 8).
REFUND_LIMITS_USD: dict[Tier, float] = {"free": 0.0, "pro": 50.0, "enterprise": 500.0}
REFUND_FREQUENCY_DAYS = 90
HIGH_PRIORITY_REASONS = frozenset({"security_or_legal", "outage", "risk_review", "customer_frustrated"})
ENTERPRISE_HIGH_REASONS = frozenset({
    "refund_request", "over_tier_limit", "duplicate_charge", "billed_after_cancellation", "refund_failed",
    "outside_refund_window", "refund_appeal", "charge_dispute_unresolved",
})


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def ticket_priority(reason: str, tier: Tier | None, frustrated: bool = False) -> Priority:
    """Escalation policy: security, legal and outages are high; Enterprise refund escalations are high; so is any
    ticket from a customer who was frustrated in this conversation (log D70)."""
    if reason in HIGH_PRIORITY_REASONS or frustrated:
        return "high"
    if tier == "enterprise" and reason in ENTERPRISE_HIGH_REASONS:
        return "high"
    return "normal"


BILLING_REASONS = frozenset({
    "refund_request", "over_tier_limit", "duplicate_charge", "billed_after_cancellation", "outside_refund_window",
    "refund_frequency_limit", "open_dispute", "contract_not_active", "charge_dispute_unresolved", "refund_failed",
    "refund_not_received", "no_card_identity",
})
SECURITY_REASONS = frozenset({"identity_not_verified", "risk_review", "security_or_legal"})
TECHNICAL_REASONS = frozenset({"tool_failure", "outage"})
# Unanswered questions go to Technical when the closest policy text was a troubleshooting guide.
TECHNICAL_DOCS = frozenset({"troubleshooting"})


def ticket_team(reason: str, doc: str | None = None) -> Team:
    """Which team gets the ticket, decided in code from why it was filed (log D44)."""
    if reason in BILLING_REASONS:
        return "billing"
    if reason in SECURITY_REASONS:
        return "account_security"
    if reason in TECHNICAL_REASONS or doc in TECHNICAL_DOCS:
        return "technical"
    return "general"


def _require_account(user_id: str) -> Account:
    account = find_account(user_id)
    if account is None:
        raise ToolError(f"Unknown user_id: {user_id}", retryable=False)
    return account


def _recent_policy_refund(ledger: RefundLedger, user_id: str, today: date) -> bool:
    """Exceptions a human made do not use up the one refund the policy allows per 90 days."""
    since = today - timedelta(days=REFUND_FREQUENCY_DAYS)
    return any(r.kind == "within_policy" and r.counts_against_charge and r.created_at >= since
               for r in ledger.refunds_for(user_id))


def _refund_block(account: Account, view: ChargeView | None, amount: float, ledger: RefundLedger,
                  today: date) -> dict[str, Any] | None:
    """Return the first rule that blocks this refund, checked in a fixed order, or None."""
    if view is None:
        return {"reason": "charge_not_found"}
    if not account.can_take_actions:
        return {"reason": "contract_not_active"}
    if view.dispute_open:
        return {"reason": "dispute_open"}
    if view.is_duplicate:
        return {"reason": "requires_human_review", "flag": "duplicate_charge"}
    if view.billed_after_cancellation:
        return {"reason": "requires_human_review", "flag": "billed_after_cancellation"}
    if not view.in_window:
        return {"reason": "outside_refund_window"}
    if amount > view.refundable_remaining_usd:
        return {"reason": "over_remaining_amount", "remaining_usd": view.refundable_remaining_usd}
    limit = REFUND_LIMITS_USD[account.tier]
    if view.refunded_usd + amount > limit:
        return {"reason": "over_tier_limit", "limit_usd": limit, "already_refunded_usd": view.refunded_usd}
    if _recent_policy_refund(ledger, account.user_id, today):
        return {"reason": "refund_frequency_limit"}
    return None


HARD_STOPS = frozenset({"charge_not_found", "over_remaining_amount"})


def check_refund_policy(*, user_id: str, charge_id: str, amount_usd: float, records: BillingRecords,
                        ledger: RefundLedger, today: date) -> ToolResult:
    """Read only. ok=False only for requests no one could grant (no such charge, more than was paid)."""
    if amount_usd <= 0:
        raise ToolError("Refund amount must be positive", retryable=False)
    account = _require_account(user_id)
    view = find_charge_view(user_id, charge_id, records, ledger, today)
    amount = round(amount_usd, 2)
    block = _refund_block(account, view, amount, ledger, today)
    if block is not None and block["reason"] in HARD_STOPS:
        return ToolResult(ok=False, data=block)
    return ToolResult(ok=True, data={
        "verdict": "within_policy" if block is None else "needs_exception",
        "rule": None if block is None else block.get("flag", block["reason"]),
        "details": block,
        "charge_id": charge_id,
        "amount_usd": amount,
        "limit_usd": REFUND_LIMITS_USD[account.tier],
        "refundable_remaining_usd": view.refundable_remaining_usd,
    })


def create_ticket(store: TicketStore, *, user_id: str | None, summary: str, reason: str, priority: Priority,
                  team: Team, issue_key: str, packet: dict[str, Any],
                  now: datetime | None = None) -> ToolResult:
    """One open ticket per issue. Asking again returns the ticket that already exists."""
    if not summary.strip():
        raise ToolError("Ticket summary is required", retryable=False)
    existing = store.find_open(issue_key)
    if existing is not None:
        return ToolResult(ok=True, data={**existing.as_dict(), "existing": True})

    ticket = Ticket(
        ticket_id=_new_id("tk"), user_id=user_id, summary=summary.strip(), reason=reason, priority=priority,
        issue_key=issue_key, status="open", created_at=now or datetime.now(UTC),
        packet=MappingProxyType(dict(packet)), team=team,
    )
    store.save(ticket)
    return ToolResult(ok=True, data={**ticket.as_dict(), "existing": False})


def _require_note(reviewer: str, note: str) -> None:
    if not reviewer.strip() or not note.strip():
        raise ToolError("A reviewer name and a note are required for a human decision", retryable=False)


def _open_ticket(store: TicketStore, ticket_id: str) -> Ticket | None:
    ticket = store.get(ticket_id)
    return ticket if ticket is not None and ticket.status == "open" else None


def decide_refund(store: TicketStore, ledger: RefundLedger, records: BillingRecords, *, ticket_id: str,
                  reviewer: str, decision: str, amount_usd: float | None, note: str, today: date,
                  now: datetime, internal_note: str = "") -> ToolResult:
    """Human agent only, never a model tool. Approve may exceed the tier limit, never what is left on the charge."""
    _require_note(reviewer, note)
    if decision not in ("approve", "deny"):
        raise ToolError(f"Unknown decision: {decision}", retryable=False)
    ticket = _open_ticket(store, ticket_id)
    if ticket is None:
        return ToolResult(ok=False, data={"reason": "ticket_not_open"})
    charge_id = ticket.packet.get("charge_id")
    if ticket.user_id is None or not charge_id:
        return ToolResult(ok=False, data={"reason": "not_a_refund_ticket"})

    if decision == "deny":
        resolution = Resolution(decision="denied", reviewer=reviewer.strip(), note=note.strip(), decided_at=now,
                                internal_note=internal_note.strip())
        store.save(replace(ticket, status="resolved", resolution=resolution))
        return ToolResult(ok=True, data={"ticket_id": ticket_id, "refund": None, "resolution": resolution.as_dict()})

    view = find_charge_view(ticket.user_id, charge_id, records, ledger, today)
    if view is None:
        return ToolResult(ok=False, data={"reason": "charge_not_found"})
    amount = round(amount_usd or 0.0, 2)
    if amount <= 0 or amount > view.refundable_remaining_usd:
        return ToolResult(ok=False, data={"reason": "over_remaining_amount",
                                          "remaining_usd": view.refundable_remaining_usd})
    # Re-checked at decision time: what the policy allows today, not what it allowed when the AI filed it.
    within = _refund_block(_require_account(ticket.user_id), view, amount, ledger, today) is None
    refund = Refund(
        refund_id=_new_id("rf"), charge_id=charge_id, user_id=ticket.user_id, amount_usd=amount,
        reason=f"Approved by {reviewer.strip()}: {note.strip()}",
        kind="within_policy" if within else "human_approved", status="pending",
        created_at=today, reference=None, failure_reason=None, idempotency_key=f"{ticket_id}:{charge_id}",
    )
    ledger.add(refund)
    resolution = Resolution(decision="approved", reviewer=reviewer.strip(), note=note.strip(), decided_at=now,
                            amount_usd=amount, refund_id=refund.refund_id, internal_note=internal_note.strip())
    store.save(replace(ticket, status="resolved", resolution=resolution))
    return ToolResult(ok=True, data={"ticket_id": ticket_id, "refund": refund_as_dict(refund),
                                     "resolution": resolution.as_dict()})


def resolve_ticket(store: TicketStore, *, ticket_id: str, reviewer: str, note: str, now: datetime,
                   internal_note: str = "") -> ToolResult:
    """Human agent only: closes a ticket that is not a refund decision."""
    _require_note(reviewer, note)
    ticket = _open_ticket(store, ticket_id)
    if ticket is None:
        return ToolResult(ok=False, data={"reason": "ticket_not_open"})
    resolution = Resolution(decision="resolved", reviewer=reviewer.strip(), note=note.strip(), decided_at=now,
                            internal_note=internal_note.strip())
    store.save(replace(ticket, status="resolved", resolution=resolution))
    return ToolResult(ok=True, data={"ticket_id": ticket_id, "refund": None, "resolution": resolution.as_dict()})
