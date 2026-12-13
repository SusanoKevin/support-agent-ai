"""One row per AI turn, for monitoring across conversations (log D62), and the public status report (D63).

No message text and no account details: only timings, models, checks and cost, so the table holds nothing
personal. Customer ratings (D68) are one row per conversation: yes or no, nothing typed. The 24-hour summary is the `turn_metrics_24h` view in db/schema.sql; scripts/check_metrics.py
judges it every night. The status page reads `build_report`, which never includes session or workspace ids.
"""

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ConfigDict

RECENT_TURNS = 20
REPORT_DAYS = 7
MAX_ROWS = 5000  # a week of demo traffic is far below this; the cap bounds a public endpoint's query


@dataclass(frozen=True)
class TurnMetric:
    at: datetime
    workspace_id: str
    session_id: str
    latency_ms: float
    models: tuple[str, ...]
    used_fallback: bool  # a step was answered by a model other than the one configured for it
    redrafts: int  # answers rewritten because a draft failed the citation or promise check
    escalation_reason: str | None
    error_code: str | None
    cost_usd: float
    # One reason per draft an answer check sent back or trimmed (log D90, P38): which gates fire, and how often.
    gate_blocks: tuple[str, ...] = ()


@dataclass(frozen=True)
class Feedback:
    """The customer's answer to "Did this solve it?" (log D68). The latest answer per conversation counts."""

    at: datetime
    workspace_id: str
    session_id: str
    resolved: bool


class NightlyCheck(BaseModel):
    """One nightly live sweep, after its single rerun of failed scenarios (scripts/report_nightly.py)."""

    model_config = ConfigDict(frozen=True)

    at: datetime
    passed: int
    total: int
    failed: list[str]
    reruns: int
    median_answer_ms: float | None
    cost_usd: float


class MetricsSink(Protocol):
    async def record(self, metric: TurnMetric) -> None: ...

    async def recent(self, since: datetime) -> list[TurnMetric]: ...

    async def record_check(self, check: NightlyCheck) -> None: ...

    async def latest_check(self) -> NightlyCheck | None: ...

    async def record_feedback(self, feedback: Feedback) -> None: ...

    async def recent_feedback(self, since: datetime) -> list[Feedback]: ...


class InMemoryMetrics:
    """Tests and the live sweep: rows stay in the process."""

    def __init__(self) -> None:
        self.rows: list[TurnMetric] = []
        self.checks: list[NightlyCheck] = []
        self.feedback: dict[str, Feedback] = {}

    async def record(self, metric: TurnMetric) -> None:
        self.rows.append(metric)

    async def recent(self, since: datetime) -> list[TurnMetric]:
        return [r for r in self.rows if r.at > since][-MAX_ROWS:]

    async def record_check(self, check: NightlyCheck) -> None:
        self.checks.append(check)

    async def latest_check(self) -> NightlyCheck | None:
        return max(self.checks, key=lambda c: c.at, default=None)

    async def record_feedback(self, feedback: Feedback) -> None:
        self.feedback = {**self.feedback, feedback.session_id: feedback}

    async def recent_feedback(self, since: datetime) -> list[Feedback]:
        return [f for f in self.feedback.values() if f.at > since][-MAX_ROWS:]


INSERT = """
insert into turn_metrics (at, workspace_id, session_id, latency_ms, models, used_fallback, redrafts,
                          escalation_reason, error_code, cost_usd, gate_blocks)
values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


RECENT = """
select at, workspace_id, session_id, latency_ms, models, used_fallback, redrafts, escalation_reason, error_code,
       cost_usd, gate_blocks
from turn_metrics where at > %s order by at desc limit %s
"""
INSERT_CHECK = """
insert into eval_runs (at, passed, total, failed, reruns, median_answer_ms, cost_usd)
values (%s, %s, %s, %s, %s, %s, %s)
"""
LATEST_CHECK = """
select at, passed, total, failed, reruns, median_answer_ms, cost_usd from eval_runs order by at desc limit 1
"""

UPSERT_FEEDBACK = """
insert into conversation_feedback (session_id, workspace_id, at, resolved) values (%s, %s, %s, %s)
on conflict (session_id) do update set at = excluded.at, resolved = excluded.resolved
"""
RECENT_FEEDBACK = """
select at, workspace_id, session_id, resolved from conversation_feedback where at > %s order by at desc limit %s
"""


class PgMetrics:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def recent(self, since: datetime) -> list[TurnMetric]:
        async with self._pool.connection() as conn:
            cursor = await conn.cursor(row_factory=dict_row).execute(RECENT, (since, MAX_ROWS))
            rows = await cursor.fetchall()
        return [TurnMetric(**{**r, "models": tuple(r["models"]), "gate_blocks": tuple(r["gate_blocks"])})
                for r in rows]

    async def record_check(self, check: NightlyCheck) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(INSERT_CHECK, (check.at, check.passed, check.total, check.failed, check.reruns,
                                              check.median_answer_ms, check.cost_usd))

    async def latest_check(self) -> NightlyCheck | None:
        async with self._pool.connection() as conn:
            cursor = await conn.cursor(row_factory=dict_row).execute(LATEST_CHECK)
            found = await cursor.fetchone()
        return NightlyCheck(**found) if found else None

    async def record(self, metric: TurnMetric) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(INSERT, (
                metric.at, metric.workspace_id, metric.session_id, metric.latency_ms, list(metric.models),
                metric.used_fallback, metric.redrafts, metric.escalation_reason, metric.error_code, metric.cost_usd,
                list(metric.gate_blocks),
            ))

    async def record_feedback(self, feedback: Feedback) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(UPSERT_FEEDBACK, (feedback.session_id, feedback.workspace_id, feedback.at,
                                                 feedback.resolved))

    async def recent_feedback(self, since: datetime) -> list[Feedback]:
        async with self._pool.connection() as conn:
            cursor = await conn.cursor(row_factory=dict_row).execute(RECENT_FEEDBACK, (since, MAX_ROWS))
            rows = await cursor.fetchall()
        return [Feedback(**r) for r in rows]


# --- the public status report (log D63) ----------------------------------------------------------------------------

class WindowStats(BaseModel):
    model_config = ConfigDict(frozen=True)

    turns: int
    p95_latency_ms: float | None
    fallback_rate: float | None
    redraft_rate: float | None
    escalation_rate: float | None
    error_rate: float | None
    cost_per_conversation_usd: float | None
    # Customer outcome next to the safety number (log D68): redraft_rate is how often the checks caught a draft.
    conversations: int = 0
    resolution_rate: float | None = None  # no handoff to a person and not rated "no"
    rated: int = 0
    helpful_rate: float | None = None  # "yes" share of rated conversations
    gate_blocks: dict[str, int] = {}  # drafts each answer check sent back (log D90)


class DayStats(BaseModel):
    model_config = ConfigDict(frozen=True)

    day: date
    turns: int
    p95_latency_ms: float | None
    escalations: int


class RecentTurn(BaseModel):
    """One turn as the public sees it: no session, workspace or message."""

    model_config = ConfigDict(frozen=True)

    at: datetime
    latency_ms: float
    models: list[str]
    used_fallback: bool
    redrafts: int
    escalation_reason: str | None
    error_code: str | None
    gate_blocks: list[str] = []


class StatusReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    generated_at: datetime
    last_24h: WindowStats
    last_7d: WindowStats
    days: list[DayStats]
    recent: list[RecentTurn]
    nightly: NightlyCheck | None


def p95(values: Sequence[float]) -> float | None:
    """Linear interpolation, as Postgres percentile_cont(0.95), so the page matches turn_metrics_24h."""
    if not values:
        return None
    ordered = sorted(values)
    rank = (len(ordered) - 1) * 0.95
    low, high = math.floor(rank), math.ceil(rank)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (rank - low), 1)


def gate_counts(rows: Sequence[TurnMetric]) -> dict[str, int]:
    """How many drafts each answer check sent back, most frequent first (log D90)."""
    return dict(Counter(b for r in rows for b in r.gate_blocks).most_common())


def _window(rows: Sequence[TurnMetric], feedback: Sequence[Feedback] = ()) -> WindowStats:
    def rate(flags: list[bool]) -> float | None:
        return sum(flags) / len(flags) if flags else None

    sessions = {r.session_id for r in rows}
    latest: dict[str, Feedback] = {}
    for f in sorted(feedback, key=lambda f: f.at):
        latest = {**latest, f.session_id: f}
    handed_off = {r.session_id for r in rows if r.escalation_reason is not None}
    unhelpful = {s for s, f in latest.items() if not f.resolved}
    return WindowStats(
        turns=len(rows), p95_latency_ms=p95([r.latency_ms for r in rows]),
        fallback_rate=rate([r.used_fallback for r in rows]), redraft_rate=rate([r.redrafts > 0 for r in rows]),
        escalation_rate=rate([r.escalation_reason is not None for r in rows]),
        error_rate=rate([r.error_code is not None for r in rows]),
        cost_per_conversation_usd=round(sum(r.cost_usd for r in rows) / len(sessions), 6) if sessions else None,
        conversations=len(sessions),
        resolution_rate=rate([s not in handed_off | unhelpful for s in sessions]),
        rated=len(latest), helpful_rate=rate([f.resolved for f in latest.values()]),
        gate_blocks=gate_counts(rows),
    )


def build_report(rows: Sequence[TurnMetric], check: NightlyCheck | None, now: datetime,
                 feedback: Sequence[Feedback] = ()) -> StatusReport:
    week = [r for r in rows if r.at > now - timedelta(days=REPORT_DAYS)]
    day = [r for r in week if r.at > now - timedelta(days=1)]
    rated_week = [f for f in feedback if f.at > now - timedelta(days=REPORT_DAYS)]
    rated_day = [f for f in rated_week if f.at > now - timedelta(days=1)]
    first_day = now.date() - timedelta(days=REPORT_DAYS - 1)
    days = []
    for offset in range(REPORT_DAYS):
        on = first_day + timedelta(days=offset)
        those = [r for r in week if r.at.date() == on]
        days.append(DayStats(day=on, turns=len(those), p95_latency_ms=p95([r.latency_ms for r in those]),
                             escalations=sum(r.escalation_reason is not None for r in those)))
    newest = sorted(week, key=lambda r: r.at, reverse=True)[:RECENT_TURNS]
    recent = [RecentTurn(at=r.at, latency_ms=r.latency_ms, models=list(r.models), used_fallback=r.used_fallback,
                         redrafts=r.redrafts, escalation_reason=r.escalation_reason, error_code=r.error_code,
                         gate_blocks=list(r.gate_blocks))
              for r in newest]
    return StatusReport(generated_at=now, last_24h=_window(day, rated_day),
                        last_7d=_window(week, rated_week), days=days, recent=recent,
                        nightly=check)
