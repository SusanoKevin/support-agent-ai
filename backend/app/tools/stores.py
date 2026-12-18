"""Stores for records the agent creates: refunds, support tickets, and notices to account holders.

Records are frozen; a store only ever adds a record or replaces one with a new version.
In-memory versions run the demo and the tests. Postgres versions replace them later (L8, L12)
behind the same protocols.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from types import MappingProxyType
from typing import Any, Literal, Mapping, Protocol

from app.expiry import IdleTracker
from app.tools.billing import Refund

Priority = Literal["low", "normal", "high"]
TicketStatus = Literal["open", "resolved"]
Team = Literal["billing", "technical", "account_security", "general"]
Decision = Literal["approved", "denied", "resolved"]


@dataclass(frozen=True)
class Resolution:
    """What a human agent decided. The AI never writes one (log D40)."""

    decision: Decision
    reviewer: str
    note: str
    decided_at: datetime
    amount_usd: float | None = None
    refund_id: str | None = None
    internal_note: str = ""  # for finance and audit; never shown to the customer

    def as_dict(self) -> dict[str, Any]:
        return {"decision": self.decision, "reviewer": self.reviewer, "note": self.note,
                "decided_at": self.decided_at.isoformat(), "amount_usd": self.amount_usd,
                "refund_id": self.refund_id, "internal_note": self.internal_note}


@dataclass(frozen=True)
class Ticket:
    ticket_id: str
    user_id: str | None
    summary: str
    reason: str
    priority: Priority
    issue_key: str
    status: TicketStatus
    created_at: datetime
    packet: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    team: Team = "general"
    resolution: Resolution | None = None
    picked_up_by: str | None = None  # the person working on it, set through the handoff API (log D78)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "user_id": self.user_id,
            "summary": self.summary,
            "reason": self.reason,
            "priority": self.priority,
            "team": self.team,
            "status": self.status,
            "created_at": self.created_at.isoformat(),
            "packet": dict(self.packet),
            "resolution": self.resolution.as_dict() if self.resolution else None,
            "picked_up_by": self.picked_up_by,
        }


class RefundLedger(Protocol):
    def refunds_for(self, user_id: str) -> tuple[Refund, ...]: ...

    def find_by_key(self, idempotency_key: str) -> Refund | None: ...

    def add(self, refund: Refund) -> None: ...


class TicketStore(Protocol):
    def get(self, ticket_id: str) -> Ticket | None: ...

    def find_open(self, issue_key: str) -> Ticket | None: ...

    def save(self, ticket: Ticket) -> None: ...

    def all(self) -> tuple[Ticket, ...]: ...


NoticeKind = Literal["request_filed", "refund_held", "refund_approved", "refund_denied"]


@dataclass(frozen=True)
class Notice:
    """A message to the email on file, never to an address given in chat (log D39)."""

    notice_id: str
    user_id: str
    to: str
    kind: NoticeKind
    subject: str
    body: str
    created_at: date


class Outbox(Protocol):
    def add(self, notice: Notice) -> None: ...

    def for_user(self, user_id: str) -> tuple[Notice, ...]: ...


class KnownDevices(Protocol):
    def seen(self, user_id: str) -> tuple[str, ...]: ...

    def add(self, user_id: str, client_ip: str) -> None: ...


class InMemoryOutbox:
    """Stands in for an email provider in the demo (log L38)."""

    def __init__(self) -> None:
        self._notices: tuple[Notice, ...] = ()

    def add(self, notice: Notice) -> None:
        self._notices = (*self._notices, notice)

    def for_user(self, user_id: str) -> tuple[Notice, ...]:
        return tuple(n for n in self._notices if n.user_id == user_id)

    def all(self) -> tuple[Notice, ...]:
        return self._notices


KNOWN_DEVICES_PER_ACCOUNT = 20


class InMemoryKnownDevices:
    """Client IPs each account has verified from, newest last, capped so memory stays bounded."""

    def __init__(self) -> None:
        self._seen: dict[str, tuple[str, ...]] = {}

    def seen(self, user_id: str) -> tuple[str, ...]:
        return self._seen.get(user_id, ())

    def add(self, user_id: str, client_ip: str) -> None:
        kept = tuple(ip for ip in self.seen(user_id) if ip != client_ip)
        self._seen = {**self._seen, user_id: (*kept, client_ip)[-KNOWN_DEVICES_PER_ACCOUNT:]}


class InMemoryRefundLedger:
    def __init__(self, seed: tuple[Refund, ...]) -> None:
        self._refunds: tuple[Refund, ...] = tuple(seed)

    def refunds_for(self, user_id: str) -> tuple[Refund, ...]:
        return tuple(r for r in self._refunds if r.user_id == user_id)

    def find_by_key(self, idempotency_key: str) -> Refund | None:
        return next((r for r in self._refunds if r.idempotency_key == idempotency_key), None)

    def add(self, refund: Refund) -> None:
        self._refunds = (*self._refunds, refund)

    def all(self) -> tuple[Refund, ...]:
        return self._refunds


class WorkspaceSettings:
    """Per-company switches set through the handoff API (P21)."""

    def __init__(self, ai_paused: bool = False) -> None:
        self._ai_paused = ai_paused

    def ai_paused(self) -> bool:
        return self._ai_paused

    def set_ai_paused(self, paused: bool) -> None:
        self._ai_paused = paused


MAX_WORKSPACES = 5_000


@dataclass(frozen=True)
class Workspace:
    """One visitor's demo company: its refund ledger, tickets and notices."""

    ledger: "InMemoryRefundLedger"
    tickets: "InMemoryTicketStore"
    outbox: InMemoryOutbox
    settings: WorkspaceSettings = field(default_factory=WorkspaceSettings)


class DemoWorkspaces:
    """One demo company per visitor, seeded from the demo billing data.

    The public demo shares one server, so with a single ledger the first visitor's refund blocks the next
    visitor's identical demo (review H1). Keyed by a browser-held workspace id, so "New session" in one
    browser keeps that visitor's refunds and the 90-day rule still holds for them. The handoff API only ever sees
    the caller's own workspace (log L46).
    """

    def __init__(self, seed: tuple[Refund, ...], limit: int = MAX_WORKSPACES,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._seed = tuple(seed)
        self._limit = limit
        self._stores: dict[str, Workspace] = {}  # least recently used first; updated in place (log D98)
        self._idle = IdleTracker(clock=clock)

    def find(self, workspace_id: str) -> Workspace | None:
        found = self._stores.get(workspace_id)
        if found is not None:
            self._use(workspace_id, found)
        return found

    def _use(self, workspace_id: str, workspace: Workspace) -> None:
        """Moves the workspace to the most recent end and records the use."""
        self._stores.pop(workspace_id, None)
        self._stores[workspace_id] = workspace
        self._idle.touch(workspace_id)

    def blank(self) -> Workspace:
        """A fresh demo company that is not kept."""
        return Workspace(InMemoryRefundLedger(self._seed), InMemoryTicketStore(), InMemoryOutbox())

    def stores_for(self, workspace_id: str) -> Workspace:
        for stale in self._idle.expired():
            self._stores.pop(stale, None)
        workspace = self._stores.get(workspace_id)
        if workspace is None:
            # Least recently used out, so a flood of new ids cannot use up the server's memory.
            while self._stores and len(self._stores) >= self._limit:
                del self._stores[next(iter(self._stores))]
            workspace = self.blank()
        self._use(workspace_id, workspace)
        return workspace


class InMemoryTicketStore:
    def __init__(self) -> None:
        self._tickets: dict[str, Ticket] = {}

    def get(self, ticket_id: str) -> Ticket | None:
        return self._tickets.get(ticket_id)

    def find_open(self, issue_key: str) -> Ticket | None:
        return next((t for t in self._tickets.values() if t.issue_key == issue_key and t.status == "open"), None)

    def save(self, ticket: Ticket) -> None:
        self._tickets = {**self._tickets, ticket.ticket_id: ticket}

    def all(self) -> tuple[Ticket, ...]:
        return tuple(self._tickets.values())
