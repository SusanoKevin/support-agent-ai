"""Everything a turn needs, built once at startup and injected, so tests swap in fakes."""

import random
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime

from app.agent.alerts import AlertSink, InMemoryAlerts
from app.agent.checker import Checker
from app.agent.llm import LLM
from app.agent.metrics import InMemoryMetrics, MetricsSink
from app.agent.sessions import SessionStore
from app.agent.state import EMAIL_FAILURE_LIMIT, EMAIL_FAILURE_WINDOW_S
from app.agent.transcripts import InMemoryTranscriptStore, TranscriptStore
from app.config import Settings
from app.rag.retriever import Retriever
from app.ratelimit import SlidingWindowLimiter
from app.tools.billing import BillingRecords
from app.tools.stores import (
    DemoWorkspaces, InMemoryKnownDevices, InMemoryOutbox, KnownDevices, Outbox, RefundLedger, TicketStore,
)
from app.voice import VoiceTokenIssuer


@dataclass(frozen=True)
class Deps:
    llm: LLM
    retriever: Retriever
    records: BillingRecords
    ledger: RefundLedger
    tickets: TicketStore
    sessions: SessionStore
    settings: Settings
    today: Callable[[], date] = date.today
    rng: random.Random = field(default_factory=random.Random)
    retry_delay_s: float = 0.3
    voice: VoiceTokenIssuer | None = None  # None = voice disabled (no key or no Live model)
    checker: Checker | None = None  # second-model review of answers, shadow mode (log D86); None = off
    # Failed identity checks per email, shared by every session, so "New session" does not reset guessing.
    email_failures: SlidingWindowLimiter = field(
        default_factory=lambda: SlidingWindowLimiter(EMAIL_FAILURE_LIMIT, EMAIL_FAILURE_WINDOW_S))
    # Notices to the email on file (log D39). Per visitor on the public demo, like refunds and tickets.
    outbox: Outbox = field(default_factory=InMemoryOutbox)
    # Client IPs each account verified from, shared by every session like the email lockout (log D38).
    known_devices: KnownDevices = field(default_factory=InMemoryKnownDevices)
    # Set on the public demo: each visitor gets their own refunds and tickets (review H1). None = shared stores.
    workspaces: DemoWorkspaces | None = None
    # Every session's full conversation for the human agent console, shared like sessions (log D42).
    transcripts: TranscriptStore = field(default_factory=InMemoryTranscriptStore)
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    # The visitor's demo company these stores belong to; the handoff API only sees its own (log L46).
    workspace_id: str = ""
    ai_paused: bool = False  # the support team paused the AI for this company (P21)
    # One row per AI turn for monitoring (log D62); Postgres in production, shared by every workspace.
    metrics: MetricsSink = field(default_factory=InMemoryMetrics)
    # Pushes "customer waiting" alerts to the support team's webhook when one is set (log D77).
    alerts: AlertSink = field(default_factory=InMemoryAlerts)

    def for_workspace(self, workspace_id: str, create: bool = True) -> "Deps":
        """The stores this visitor sees. The email lockout, known devices and transcripts stay shared on purpose
        (log P16, D38, D42)."""
        if self.workspaces is None:
            return replace(self, workspace_id=workspace_id)
        ws = (self.workspaces.stores_for(workspace_id) if create
              else self.workspaces.find(workspace_id) or self.workspaces.blank())
        return replace(self, ledger=ws.ledger, tickets=ws.tickets, outbox=ws.outbox,
                       workspace_id=workspace_id, ai_paused=ws.settings.ai_paused())
