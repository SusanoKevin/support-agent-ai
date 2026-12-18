"""Forgetting idle visitors (log D98). An app-level garbage collector: Python frees only what nothing refers to, and
the in-memory stores refer to every session forever, so "unused" needs a rule. The rule is 24 hours without a write.

Sweeps run on writes, at most once a minute, so there is no background task. The stores update their own dicts in
place; the values they hold stay frozen.
"""

import asyncio
import time
from collections.abc import Callable

IDLE_TTL_S = 24 * 60 * 60
SWEEP_EVERY_S = 60


class IdleTracker:
    """Last use per key. `expired` returns, and forgets, keys idle past the TTL, at most once per sweep interval."""

    def __init__(self, ttl_s: float = IDLE_TTL_S, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl_s = ttl_s
        self._clock = clock
        self._last_used: dict[str, float] = {}
        self._last_sweep = clock()

    def touch(self, key: str) -> None:
        self._last_used[key] = self._clock()

    def expired(self) -> list[str]:
        now = self._clock()
        if now - self._last_sweep < SWEEP_EVERY_S:
            return []
        self._last_sweep = now
        stale = [key for key, used in self._last_used.items() if now - used > self._ttl_s]
        for key in stale:
            del self._last_used[key]
        return stale


class SessionLocks:
    """One asyncio lock per session, so turns on a session run one at a time (log L13). Idle locks are dropped;
    a held lock never is, because a second lock for the same session would let two turns overlap."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._idle = IdleTracker(clock=clock)

    @property
    def tracked(self) -> int:
        return len(self._locks)

    def __call__(self, session_id: str) -> asyncio.Lock:
        for stale in self._idle.expired():
            if self._locks[stale].locked():
                self._idle.touch(stale)
            else:
                del self._locks[stale]
        self._idle.touch(session_id)
        return self._locks.setdefault(session_id, asyncio.Lock())
