"""Phase 2 and 3 hardening: limiter cost and the /updates cap (S3), the team view's own chats (S10), nosniff (S8),
agent names (S6) and the API docs switch (S9)."""

from datetime import UTC, datetime, timedelta

import pytest

from app.agent import console
from app.agent.transcripts import InMemoryTranscriptStore
from app.config import Settings
from app.main import UPDATES_PER_IP_PER_MINUTE, create_app
from app.ratelimit import SlidingWindowLimiter
from tests.test_api_agent import AUTH, _app, _call, desk
from tests.test_orchestrator import make_deps
from tests.test_ratelimit import Clock

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_limiter_leaves_other_keys_alone_until_the_window_has_passed():
    clock = Clock()
    limiter = SlidingWindowLimiter(limit=5, window_s=60, clock=clock)
    clock.now += 1
    limiter.add("old")
    clock.now += 59  # first sweep: "old" is still inside its window
    limiter.add("b")
    clock.now += 30  # "old" has expired, but the next sweep is not due
    limiter.add("c")
    assert limiter.tracked_keys == 3
    clock.now += 30
    limiter.add("c")
    assert limiter.tracked_keys == 1


async def test_updates_are_capped_per_ip_across_session_ids():
    app = create_app(deps=make_deps())
    for i in range(UPDATES_PER_IP_PER_MINUTE):
        assert (await _call(app, "GET", f"/api/sessions/session-{i:05d}/updates")).status_code == 200
    over = await _call(app, "GET", "/api/sessions/session-fresh/updates")
    assert over.status_code == 429 and over.headers["Retry-After"]


def test_recent_for_is_scoped_newest_first_and_forgets_with_the_transcript():
    clock = Clock()
    store = InMemoryTranscriptStore(clock=clock)
    store.append("mine-old", "me", "customer", "hi", NOW)
    for i in range(1100):
        store.append(f"other-{i}", "them", "customer", "hi", NOW + timedelta(seconds=i + 1))
    store.append("mine-new", "me", "customer", "hi", NOW + timedelta(hours=1))
    assert [t.session_id for t in store.recent_for("me", 50)] == ["mine-new", "mine-old"]
    assert [t.session_id for t in store.recent_for("me", 1)] == ["mine-new"]
    assert store.recent_for("nobody", 50) == ()
    clock.now += 25 * 60 * 60
    store.append("later", "me", "customer", "hi", NOW + timedelta(days=2))
    assert [t.session_id for t in store.recent_for("me", 50)] == ["later"]
    assert store.recent_for("them", 50) == ()


def test_team_view_still_lists_an_older_chat_on_a_busy_day():
    deps = make_deps()
    deps.transcripts.append("session-mine", deps.workspace_id, "customer", "hi", NOW)
    for i in range(1100):
        deps.transcripts.append(f"session-{i}", "someone-else", "customer", "hi", NOW + timedelta(seconds=i + 1))
    assert [row["session_id"] for row in console.list_conversations(deps)] == ["session-mine"]


@pytest.mark.parametrize("path", ["/health", "/api/help/nothing-here"])
async def test_every_response_carries_nosniff(path):
    response = await _call(create_app(deps=make_deps()), "GET", path)
    assert response.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("name", ["Kim2", "<img onerror>", "Kim_B", ".Kim", "a@b"])
async def test_agent_name_with_digits_or_symbols_is_refused(name):
    app, _ = _app()
    assert (await _call(app, "GET", "/api/agent/tickets", headers=desk(name))).status_code == 422


@pytest.mark.parametrize("name", ["Kim", "Mary-Jane O'Neil Jr.", "Demo visitor"])
async def test_ordinary_agent_names_are_accepted(name):
    app, _ = _app()
    assert (await _call(app, "GET", "/api/agent/tickets", headers={**AUTH, "X-Agent-Name": name})).status_code == 200


@pytest.mark.parametrize("enabled, status", [(True, 200), (False, 404)])
async def test_api_docs_can_be_switched_off(enabled, status):
    app = create_app(deps=make_deps(), settings=Settings(_env_file=None, api_docs=enabled))
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await _call(app, "GET", path)).status_code == status
