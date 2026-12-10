"""One row per AI turn, for monitoring across conversations (log D62), and the public status report (D63).

No message text and no account details: only timings, models, checks and cost, so the table holds nothing
personal. The 24-hour summary is the `turn_metrics_24h` view in db/schema.sql; scripts/check_metrics.py
judges it every night. The status page reads `build_report`, which never includes session or workspace ids.
"""

import math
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


class InMemoryMetrics:
    """Tests and the live sweep: rows stay in the process."""

    def __init__(self) -> None:
        self.rows: list[TurnMetric] = []
        self.checks: list[NightlyCheck] = []

    async def record(self, metric: TurnMetric) -> None:
        self.rows.append(metric)

    async def recent(self, since: datetime) -> list[TurnMetric]:
        return [r for r in self.rows if r.at > since][-MAX_ROWS:]

    async def record_check(self, check: NightlyCheck) -> None:
        self.checks.append(check)

    async def latest_check(self) -> NightlyCheck | None:
        return max(self.checks, key=lambda c: c.at, default=None)


INSERT = """
insert into turn_metrics (at, workspace_id, session_id, latency_ms, models, used_fallback, redrafts,
                          escalation_reason, error_code, cost_usd)
values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


RECENT = """
select at, workspace_id, session_id, latency_ms, models, used_fallback, redrafts, escalation_reason, error_code,
       cost_usd
from turn_metrics where at > %s order by at desc limit %s
"""
INSERT_CHECK = """
insert into eval_runs (at, passed, total, failed, reruns, median_answer_ms, cost_usd)
values (%s, %s, %s, %s, %s, %s, %s)
"""
LATEST_CHECK = """
select at, passed, total, failed, reruns, median_answer_ms, cost_usd from eval_runs order by at desc limit 1
"""


class PgMetrics:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def recent(self, since: datetime) -> list[TurnMetric]:
        async with self._pool.connection() as conn:
            cursor = await conn.cursor(row_factory=dict_row).execute(RECENT, (since, MAX_ROWS))
            rows = await cursor.fetchall()
        return [TurnMetric(**{**r, "models": tuple(r["models"])}) for r in rows]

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
            ))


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


def _window(rows: Sequence[TurnMetric]) -> WindowStats:
    def rate(flags: list[bool]) -> float | None:
        return sum(flags) / len(flags) if flags else None

    sessions = {r.session_id for r in rows}
    return WindowStats(
        turns=len(rows), p95_latency_ms=p95([r.latency_ms for r in rows]),
        fallback_rate=rate([r.used_fallback for r in rows]), redraft_rate=rate([r.redrafts > 0 for r in rows]),
        escalation_rate=rate([r.escalation_reason is not None for r in rows]),
        error_rate=rate([r.error_code is not None for r in rows]),
        cost_per_conversation_usd=round(sum(r.cost_usd for r in rows) / len(sessions), 6) if sessions else None,
    )


def build_report(rows: Sequence[TurnMetric], check: NightlyCheck | None, now: datetime) -> StatusReport:
    week = [r for r in rows if r.at > now - timedelta(days=REPORT_DAYS)]
    day = [r for r in week if r.at > now - timedelta(days=1)]
    first_day = now.date() - timedelta(days=REPORT_DAYS - 1)
    days = []
    for offset in range(REPORT_DAYS):
        on = first_day + timedelta(days=offset)
        those = [r for r in week if r.at.date() == on]
        days.append(DayStats(day=on, turns=len(those), p95_latency_ms=p95([r.latency_ms for r in those]),
                             escalations=sum(r.escalation_reason is not None for r in those)))
    newest = sorted(week, key=lambda r: r.at, reverse=True)[:RECENT_TURNS]
    recent = [RecentTurn(at=r.at, latency_ms=r.latency_ms, models=list(r.models), used_fallback=r.used_fallback,
                         redrafts=r.redrafts, escalation_reason=r.escalation_reason, error_code=r.error_code)
              for r in newest]
    return StatusReport(generated_at=now, last_24h=_window(day), last_7d=_window(week), days=days, recent=recent,
                        nightly=check)
