"""The full conversation a human agent reads through the handoff API (log D42).

Separate from `AgentState.history`, which keeps only the last few turns for the prompt. Entries are
frozen and only ever appended. In memory for the demo, like sessions (L12).
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from app.expiry import IdleTracker

Role = Literal["customer", "assistant", "human_agent", "system"]
MAX_ENTRIES = 500  # per session, so one long chat cannot grow memory without bound


@dataclass(frozen=True)
class Entry:
    seq: int
    role: Role
    text: str
    at: datetime
    author: str | None = None  # the human agent's name on human_agent entries
    citations: tuple[tuple[str, str], ...] = ()  # (chunk id, version) an AI answer cited (log D71)

    def as_dict(self) -> dict[str, object]:
        return {"seq": self.seq, "role": self.role, "text": self.text, "at": self.at.isoformat(),
                "author": self.author,
                "citations": [{"chunk_id": cid, "version": version} for cid, version in self.citations]}


@dataclass(frozen=True)
class Transcript:
    session_id: str
    workspace_id: str
    entries: tuple[Entry, ...]
    last_seq: int
    updated_at: datetime


class TranscriptStore(Protocol):
    def get(self, session_id: str) -> Transcript | None: ...

    def append(self, session_id: str, workspace_id: str, role: Role, text: str, at: datetime,
               author: str | None = None, citations: tuple[tuple[str, str], ...] = ()) -> Entry: ...

    def since(self, session_id: str, after_seq: int) -> tuple[Entry, ...]: ...

    def recent_for(self, workspace_id: str, limit: int) -> tuple[Transcript, ...]: ...


class InMemoryTranscriptStore:
    """Transcripts idle for a day are forgotten on a later append (log D98), like their sessions."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._transcripts: dict[str, Transcript] = {}
        self._idle = IdleTracker(clock=clock)
        self._by_workspace: dict[str, set[str]] = {}  # so one visitor's list never walks everyone's (log D101)

    def get(self, session_id: str) -> Transcript | None:
        return self._transcripts.get(session_id)

    def append(self, session_id: str, workspace_id: str, role: Role, text: str, at: datetime,
               author: str | None = None, citations: tuple[tuple[str, str], ...] = ()) -> Entry:
        current = self._transcripts.get(session_id)
        seq = (current.last_seq if current else 0) + 1
        entry = Entry(seq=seq, role=role, text=text, at=at, author=author, citations=citations)
        entries = (*(current.entries if current else ()), entry)[-MAX_ENTRIES:]
        workspace = current.workspace_id if current else workspace_id
        for stale in self._idle.expired():
            self._forget(stale)
        self._transcripts[session_id] = Transcript(session_id, workspace, entries, seq, at)
        self._by_workspace.setdefault(workspace, set()).add(session_id)
        self._idle.touch(session_id)
        return entry

    def since(self, session_id: str, after_seq: int) -> tuple[Entry, ...]:
        current = self._transcripts.get(session_id)
        return tuple(e for e in current.entries if e.seq > after_seq) if current else ()

    def recent_for(self, workspace_id: str, limit: int) -> tuple[Transcript, ...]:
        mine = (self._transcripts[sid] for sid in self._by_workspace.get(workspace_id, ()))
        return tuple(sorted(mine, key=lambda t: t.updated_at, reverse=True)[:limit])

    def _forget(self, session_id: str) -> None:
        gone = self._transcripts.pop(session_id, None)
        if gone is None:
            return
        sessions = self._by_workspace[gone.workspace_id]
        sessions.discard(session_id)
        if not sessions:
            del self._by_workspace[gone.workspace_id]
