"""Session storage for `AgentState` between turns. In memory for now; Postgres behind the same protocol later (L12)."""

import time
from collections.abc import Callable
from typing import Protocol

from app.agent.state import AgentState
from app.expiry import IdleTracker


class SessionStore(Protocol):
    def get(self, session_id: str) -> AgentState | None: ...

    def save(self, state: AgentState) -> None: ...


class InMemorySessionStore:
    """Sessions idle for a day are forgotten on a later save (log D98). The dict is updated in place; the states
    in it are frozen."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._sessions: dict[str, AgentState] = {}
        self._idle = IdleTracker(clock=clock)

    def get(self, session_id: str) -> AgentState | None:
        return self._sessions.get(session_id)

    def save(self, state: AgentState) -> None:
        for stale in self._idle.expired():
            self._sessions.pop(stale, None)
        self._sessions[state.session_id] = state
        self._idle.touch(state.session_id)
