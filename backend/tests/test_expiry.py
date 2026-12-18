"""Idle visitors are forgotten after a day, so memory follows active visitors, not everyone since the last restart."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime

from app.agent.sessions import InMemorySessionStore
from app.agent.state import AgentState
from app.agent.transcripts import InMemoryTranscriptStore
from app.expiry import IDLE_TTL_S, SWEEP_EVERY_S, IdleTracker, SessionLocks
from app.tools.stores import DemoWorkspaces

AT = datetime(2026, 12, 15, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_tracker_returns_keys_idle_past_the_ttl():
    clock = Clock()
    tracker = IdleTracker(clock=clock)
    tracker.touch("old")
    clock.now += IDLE_TTL_S - 10
    tracker.touch("recent")
    clock.now += 11
    assert tracker.expired() == ["old"]
    clock.now += SWEEP_EVERY_S
    assert tracker.expired() == []  # already gone


def test_tracker_does_not_sweep_twice_within_a_minute():
    clock = Clock()
    tracker = IdleTracker(clock=clock)
    tracker.touch("a")
    tracker.touch("b")
    clock.now += IDLE_TTL_S + 1
    assert tracker.expired() == ["a", "b"]
    tracker.touch("c")
    clock.now += IDLE_TTL_S + 1
    tracker.touch("d")  # touched just now, but c is idle
    assert tracker.expired() == ["c"]
    tracker.touch("e")
    clock.now += SWEEP_EVERY_S - 1
    assert tracker.expired() == []


def test_a_session_idle_for_a_day_is_forgotten_on_the_next_save():
    clock = Clock()
    store = InMemorySessionStore(clock=clock)
    store.save(AgentState(session_id="session-old"))
    clock.now += IDLE_TTL_S + 1
    store.save(AgentState(session_id="session-new"))
    assert store.get("session-old") is None
    assert store.get("session-new") is not None


def test_saving_a_session_again_keeps_it():
    clock = Clock()
    store = InMemorySessionStore(clock=clock)
    state = AgentState(session_id="session-1")
    store.save(state)
    clock.now += IDLE_TTL_S - 1
    store.save(replace(state, turn=1))
    clock.now += 2
    store.save(AgentState(session_id="session-2"))
    assert store.get("session-1") == replace(state, turn=1)


def test_a_transcript_idle_for_a_day_is_forgotten_on_the_next_append():
    clock = Clock()
    store = InMemoryTranscriptStore(clock=clock)
    store.append("session-old", "visitor-a", "customer", "hi", AT)
    clock.now += IDLE_TTL_S + 1
    store.append("session-new", "visitor-a", "customer", "hi", AT)
    assert store.get("session-old") is None
    assert store.get("session-new") is not None


def test_a_workspace_idle_for_a_day_is_forgotten():
    clock = Clock()
    workspaces = DemoWorkspaces((), clock=clock)
    workspaces.stores_for("visitor-old")
    clock.now += IDLE_TTL_S + 1
    workspaces.stores_for("visitor-new")
    assert workspaces.find("visitor-old") is None
    assert workspaces.find("visitor-new") is not None


def test_past_the_cap_the_least_recently_used_workspace_goes():
    workspaces = DemoWorkspaces((), limit=2)
    workspaces.stores_for("visitor-1")
    workspaces.stores_for("visitor-2")
    workspaces.stores_for("visitor-1")  # used again, so visitor-2 is now the least recent
    workspaces.stores_for("visitor-3")
    assert workspaces.find("visitor-1") is not None
    assert workspaces.find("visitor-2") is None


def test_the_same_session_always_gets_the_same_lock():
    locks = SessionLocks()
    assert locks("session-1") is locks("session-1")
    assert locks("session-1") is not locks("session-2")


def test_an_idle_lock_is_dropped_but_a_held_one_never_is():
    async def scenario() -> None:
        clock = Clock()
        locks = SessionLocks(clock=clock)
        idle, held = locks("session-idle"), locks("session-held")
        await held.acquire()
        clock.now += IDLE_TTL_S + 1
        locks("session-other")  # any call may sweep
        assert locks.tracked == 2  # idle dropped; held and other kept
        assert locks("session-held") is held
        assert locks("session-idle") is not idle  # a new lock, since nobody held the old one
        held.release()

    asyncio.run(scenario())
