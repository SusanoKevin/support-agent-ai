"""The public status page and the nightly summary (log D63): totals only, never who was in a conversation."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from app.agent.metrics import RECENT_TURNS, InMemoryMetrics, NightlyCheck, TurnMetric, build_report
from app.main import STATUS_PER_MINUTE, create_app
from scripts.check_metrics import as_markdown
from scripts.report_nightly import merge, summary_markdown
from tests.test_api_agent import _call
from tests.test_orchestrator import make_deps

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def row(minutes_ago: float = 5, latency_ms: float = 1000.0, session: str = "secret-session-1", **fields) -> TurnMetric:
    defaults = {"models": ("gemini-3.5-flash-lite",), "used_fallback": False, "redrafts": 0,
                "escalation_reason": None, "error_code": None, "cost_usd": 0.001}
    return TurnMetric(at=NOW - timedelta(minutes=minutes_ago), workspace_id="secret-workspace", session_id=session,
                      latency_ms=latency_ms, **{**defaults, **fields})


CHECK = NightlyCheck(at=NOW - timedelta(hours=6), passed=43, total=43, failed=[], reruns=2,
                     median_answer_ms=812.0, cost_usd=0.0237)


# --- the report --------------------------------------------------------------------------------------------------

def test_windows_split_the_last_day_from_the_last_week():
    rows = [row(5, 1000.0), row(10, 3000.0, escalation_reason="wants_human", session="s2"),
            row(60 * 24 * 3, 9000.0, used_fallback=True, session="s3")]
    report = build_report(rows, None, NOW)
    assert report.last_24h.turns == 2 and report.last_7d.turns == 3
    assert report.last_24h.escalation_rate == 0.5 and report.last_24h.fallback_rate == 0.0
    assert report.last_7d.fallback_rate == 1 / 3
    assert report.last_24h.cost_per_conversation_usd == 0.001  # two turns, two conversations


def test_p95_interpolates_like_postgres_percentile_cont():
    rows = [row(i + 1, float(ms)) for i, ms in enumerate([100, 200, 300, 400, 500])]
    assert build_report(rows, None, NOW).last_24h.p95_latency_ms == 480.0


def test_rows_older_than_a_week_are_ignored_and_empty_windows_have_no_rates():
    report = build_report([row(60 * 24 * 8)], None, NOW)
    assert report.last_7d.turns == 0 and report.last_7d.p95_latency_ms is None and report.last_7d.error_rate is None


def test_seven_days_oldest_first_including_quiet_days():
    report = build_report([row(5), row(60 * 24 * 2, escalation_reason="refund_request")], None, NOW)
    assert [d.day.isoformat() for d in report.days] == [f"2026-12-{n:02d}" for n in range(4, 11)]
    assert [d.turns for d in report.days] == [0, 0, 0, 0, 1, 0, 1]
    assert report.days[4].escalations == 1


def test_recent_turns_newest_first_and_capped():
    rows = [row(i + 1) for i in range(RECENT_TURNS + 5)]
    recent = build_report(rows, CHECK, NOW).recent
    assert len(recent) == RECENT_TURNS and recent[0].at > recent[1].at


def test_the_latest_nightly_check_is_included():
    assert build_report([], CHECK, NOW).nightly == CHECK


# --- the route ---------------------------------------------------------------------------------------------------

def status_app(rows=(), check=None):
    metrics = InMemoryMetrics()
    metrics.rows.extend(rows)
    if check is not None:
        metrics.checks.append(check)
    deps = replace(make_deps(), metrics=metrics, now=lambda: NOW)
    return create_app(deps=deps), metrics


async def test_status_route_never_returns_session_or_workspace_ids():
    app, _ = status_app([row(5)], CHECK)
    response = await _call(app, "GET", "/api/status")
    assert response.status_code == 200
    body = response.text
    assert "secret-session" not in body and "secret-workspace" not in body
    assert "session_id" not in body and "workspace_id" not in body
    assert response.json()["last_24h"]["turns"] == 1 and response.json()["nightly"]["passed"] == 43


async def test_status_is_cached_so_a_busy_page_does_not_hit_the_database_each_time():
    app, metrics = status_app([row(5)])
    calls = []
    original = metrics.recent

    async def counting(since):
        calls.append(since)
        return await original(since)

    metrics.recent = counting
    await _call(app, "GET", "/api/status")
    await _call(app, "GET", "/api/status")
    assert len(calls) == 1


async def test_status_is_rate_limited_per_ip():
    app, _ = status_app()
    for _ in range(STATUS_PER_MINUTE):
        assert (await _call(app, "GET", "/api/status")).status_code == 200
    limited = await _call(app, "GET", "/api/status")
    assert limited.status_code == 429 and "Retry-After" in limited.headers


# --- the nightly summary (scripts/report_nightly.py, scripts/check_metrics.py) -----------------------------------

def sweep(*results, cost=0.02):
    return {"summary": {"cost_usd": cost, "answer_ms_median_main_model": 800.0},
            "results": [{"id": sid, "passed": ok, "failures": [] if ok else ["model error"]} for sid, ok in results]}


def test_a_rerun_that_passes_replaces_the_first_failure():
    check = merge(sweep(("S1", True), ("S5.2", False), ("P5", False)), sweep(("S5.2", True), ("P5", False)), NOW)
    assert (check.passed, check.total, check.failed, check.reruns) == (2, 3, ["P5"], 2)
    assert check.median_answer_ms == 800.0 and check.cost_usd == 0.04


def test_no_rerun_when_everything_passed():
    check = merge(sweep(("S1", True), ("S2", True)), None, NOW)
    assert (check.passed, check.total, check.failed, check.reruns) == (2, 2, [], 0)


def test_the_run_summary_names_what_still_fails():
    text = summary_markdown(merge(sweep(("S1", True), ("P5", False)), None, NOW))
    assert "1 of 2" in text and "P5" in text


def test_the_traffic_summary_says_when_there_is_too_little_to_judge():
    quiet = as_markdown({"turns": 3, "p95_latency_ms": 900.0}, [])
    assert "3" in quiet and "not judged" in quiet.lower()
    loud = as_markdown({"turns": 50, "p95_latency_ms": 30000.0}, ["p95_latency_ms is 3e+04, above the limit of 15000"])
    assert "above the limit" in loud
