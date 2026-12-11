"""Customer ratings and the quality numbers next to them (log D68): resolution counts a handoff or a "no" as unresolved,
so the page cannot look good by keeping people away from the team (Klarna) or by answering without checks (Intercom)."""

from dataclasses import replace
from datetime import timedelta

from app.agent.metrics import Feedback, InMemoryMetrics, build_report
from app.main import FEEDBACK_PER_MINUTE, create_app
from tests.test_api_agent import _call, _chat
from tests.test_orchestrator import C, make_deps
from tests.test_status import NOW, row

SID = "session-rate-0001"


def rating(session: str, resolved: bool, minutes_ago: float = 1) -> Feedback:
    return Feedback(at=NOW - timedelta(minutes=minutes_ago), workspace_id="secret-workspace", session_id=session,
                    resolved=resolved)


# --- the report --------------------------------------------------------------------------------------------------

def test_resolution_excludes_handoffs_and_conversations_rated_unhelpful():
    rows = [row(5, session="a"), row(5, session="b", escalation_reason="refund_request"), row(5, session="c"),
            row(5, session="d")]
    report = build_report(rows, None, NOW, [rating("c", False), rating("d", True)])
    day = report.last_24h
    assert day.conversations == 4
    assert day.resolution_rate == 0.5  # a and d; b went to a person, c said it did not help
    assert day.rated == 2 and day.helpful_rate == 0.5


def test_the_latest_rating_of_a_conversation_counts():
    report = build_report([row(5, session="a")], None, NOW, [rating("a", False, 3), rating("a", True, 1)])
    assert report.last_24h.rated == 1 and report.last_24h.helpful_rate == 1.0 and report.last_24h.resolution_rate == 1.0


def test_no_ratings_means_no_helpful_rate():
    report = build_report([row(5)], None, NOW)
    assert report.last_24h.rated == 0 and report.last_24h.helpful_rate is None
    assert report.last_24h.resolution_rate == 1.0


def test_ratings_outside_the_window_are_ignored():
    report = build_report([row(5, session="a")], None, NOW, [rating("a", False, 60 * 24 * 2)])
    assert report.last_24h.rated == 0 and report.last_7d.rated == 1


# --- the route ---------------------------------------------------------------------------------------------------

def feedback_app():
    metrics = InMemoryMetrics()
    deps = replace(make_deps(C("policy_question")), metrics=metrics, now=lambda: NOW)
    return create_app(deps=deps), metrics, deps


async def rate(app, resolved: bool, sid: str = SID, workspace: str = "visitor-a1"):
    return await _call(app, "POST", f"/api/sessions/{sid}/feedback",
                       json={"resolved": resolved, "workspace_id": workspace})


async def test_a_rating_is_stored_and_a_second_one_replaces_it():
    app, metrics, _ = feedback_app()
    await _chat(app, "how do refunds work?", sid=SID)
    assert (await rate(app, False)).status_code == 200
    assert (await rate(app, True)).status_code == 200
    stored = await metrics.recent_feedback(NOW - timedelta(days=1))
    assert [(f.session_id, f.resolved, f.workspace_id) for f in stored] == [(SID, True, "visitor-a1")]


async def test_a_session_with_no_conversation_cannot_be_rated():
    app, metrics, _ = feedback_app()
    response = await rate(app, True, sid="session-never-chatted")
    assert response.status_code == 404
    assert await metrics.recent_feedback(NOW - timedelta(days=1)) == []


async def test_ratings_are_rate_limited_per_ip():
    app, _, _ = feedback_app()
    for _ in range(FEEDBACK_PER_MINUTE):
        await rate(app, True, sid="session-never-chatted")
    limited = await rate(app, True, sid="session-never-chatted")
    assert limited.status_code == 429


async def test_a_failing_store_answers_503_and_says_so():
    app, metrics, deps = feedback_app()
    deps.transcripts.append(SID, "visitor-a1", "customer", "hi", NOW)

    async def broken(_):
        raise RuntimeError("database down")

    metrics.record_feedback = broken
    response = await rate(app, True)
    assert response.status_code == 503 and response.json()["detail"]["retryable"] is True


async def test_the_status_route_shows_the_rating_without_ids():
    app, metrics, _ = feedback_app()
    metrics.rows.append(row(5, session=SID))
    await metrics.record_feedback(rating(SID, True))
    body = (await _call(app, "GET", "/api/status")).json()
    assert body["last_24h"]["helpful_rate"] == 1.0 and body["last_24h"]["resolution_rate"] == 1.0
    assert SID not in str(body)
