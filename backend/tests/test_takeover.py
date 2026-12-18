"""The full transcript a human agent reads, and a takeover that keeps the AI silent (log D41, D42)."""

from dataclasses import replace
from datetime import UTC, datetime

from app.agent.llm import LLMReply
from app.agent.transcripts import MAX_ENTRIES, InMemoryTranscriptStore
from tests.test_orchestrator import C, MAYA, FakeLLM, make_deps, text, tools, turn

AT = datetime(2026, 11, 19, 10, 0, tzinfo=UTC)


class SilentLLM(FakeLLM):
    """Fails the test if the AI is asked anything while a person has the chat."""

    async def classify(self, message: str, recent_turns: str) -> LLMReply:
        raise AssertionError("the model was called during a takeover")

    async def generate(self, system: str, prompt: str) -> LLMReply:
        raise AssertionError("the model was called during a takeover")


def test_transcript_keeps_every_entry_in_order_with_its_workspace():
    store = InMemoryTranscriptStore()
    store.append("s1", "w1", "customer", "hi", AT)
    second = store.append("s1", "w1", "assistant", "hello", AT)
    transcript = store.get("s1")
    assert [e.seq for e in transcript.entries] == [1, 2] and second.seq == 2
    assert transcript.workspace_id == "w1"
    assert [e.text for e in store.since("s1", 1)] == ["hello"]


def test_transcript_is_capped_but_sequence_numbers_keep_counting():
    store = InMemoryTranscriptStore()
    for i in range(MAX_ENTRIES + 5):
        store.append("s1", "w1", "customer", str(i), AT)
    entries = store.get("s1").entries
    assert len(entries) == MAX_ENTRIES and entries[-1].seq == MAX_ENTRIES + 5


def test_recent_lists_the_latest_active_sessions_first():
    store = InMemoryTranscriptStore()
    store.append("old", "w", "customer", "a", AT)
    store.append("new", "w", "customer", "b", AT.replace(hour=11))
    assert [t.session_id for t in store.recent_for("w", 10)] == ["new", "old"]


async def test_every_turn_is_recorded_beyond_the_prompt_history():
    deps = make_deps(*[C("other") for _ in range(8)])
    for i in range(8):
        await turn(deps, message=f"message {i}")
    entries = deps.transcripts.get("session-0001").entries
    assert len(entries) == 16  # the prompt keeps only the last 6 turns; the human agent sees all of them
    assert [e.role for e in entries[:2]] == ["customer", "assistant"]
    assert entries[0].text == "message 0"


async def test_during_a_takeover_the_ai_never_runs_and_the_message_is_kept():
    deps = make_deps(C("refund_request", amount_usd=30, **MAYA))
    await turn(deps)
    state = deps.sessions.get("session-0001")
    deps.sessions.save(replace(state, mode="human", human_agent="Alex"))
    deps = replace(deps, llm=SilentLLM([]))
    events = await turn(deps, message="are you a real person?")
    assert tools(events) == [] and text(events) == ""
    assert deps.transcripts.get("session-0001").entries[-1].text == "are you a real person?"
    assert deps.sessions.get("session-0001").history[-1] == ("customer", "are you a real person?")
