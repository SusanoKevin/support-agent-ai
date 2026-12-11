"""The full conversation a human agent reads through the handoff API (log D42).

Separate from `AgentState.history`, which keeps only the last few turns for the prompt. Entries are
frozen and only ever appended. In memory for the demo, like sessions (L12).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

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

    def recent(self, limit: int) -> tuple[Transcript, ...]: ...


class InMemoryTranscriptStore:
    def __init__(self) -> None:
        self._transcripts: dict[str, Transcript] = {}

    def get(self, session_id: str) -> Transcript | None:
        return self._transcripts.get(session_id)

    def append(self, session_id: str, workspace_id: str, role: Role, text: str, at: datetime,
               author: str | None = None, citations: tuple[tuple[str, str], ...] = ()) -> Entry:
        current = self._transcripts.get(session_id)
        seq = (current.last_seq if current else 0) + 1
        entry = Entry(seq=seq, role=role, text=text, at=at, author=author, citations=citations)
        entries = (*(current.entries if current else ()), entry)[-MAX_ENTRIES:]
        workspace = current.workspace_id if current else workspace_id
        self._transcripts = {**self._transcripts, session_id: Transcript(session_id, workspace, entries, seq, at)}
        return entry

    def since(self, session_id: str, after_seq: int) -> tuple[Entry, ...]:
        current = self._transcripts.get(session_id)
        return tuple(e for e in current.entries if e.seq > after_seq) if current else ()

    def recent(self, limit: int) -> tuple[Transcript, ...]:
        ordered = sorted(self._transcripts.values(), key=lambda t: t.updated_at, reverse=True)
        return tuple(ordered[:limit])
