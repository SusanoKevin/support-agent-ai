"""What the AI cited, and which version of that text (log D71). The Air Canada tribunal held the company to what its
chatbot said; a content hash of each cited section is kept with the reply, so the record shows the exact policy text
behind an answer even after the doc is edited."""

import hashlib

from app.agent import console
from app.rag.retriever import Chunk
from tests.test_orchestrator import C, escalation, make_deps, turn

POLICY_TEXT = "policy text"  # what FakeRetriever's chunks hold
VERSION = hashlib.sha256(POLICY_TEXT.encode()).hexdigest()[:12]


def test_a_chunk_version_is_a_hash_of_its_text():
    chunk = Chunk(chunk_id="refunds:1:0", doc="refunds", heading="h", text=POLICY_TEXT, tiers=("pro",), similarity=0.7)
    assert chunk.version == VERSION
    assert Chunk(**{**chunk.as_dict(), "tiers": ("pro",), "text": "policy text, edited"}).version != VERSION


async def test_an_answer_records_the_versions_it_cited():
    deps = make_deps(C("policy_question"))
    await turn(deps, message="how do refunds work?")
    reply = deps.transcripts.get("session-0001").entries[-1]
    assert reply.role == "assistant"
    assert reply.citations == (("refunds:1:0", VERSION),)  # cited, not every chunk retrieved


async def test_the_handoff_api_shows_the_cited_versions():
    deps = make_deps(C("policy_question"))
    await turn(deps, message="how do refunds work?")
    deps = deps.for_workspace("session-0001")
    entries = console.conversation(deps, "session-0001")["entries"]
    assert entries[-1]["citations"] == [{"chunk_id": "refunds:1:0", "version": VERSION}]
    assert entries[0]["citations"] == []


async def test_a_fixed_reply_cites_nothing():
    deps = make_deps(C("other"))
    await turn(deps, message="hello")
    assert deps.transcripts.get("session-0001").entries[-1].citations == ()


async def test_a_ticket_keeps_the_versions_of_the_policy_text_retrieved():
    deps = make_deps(C("policy_question"), answers=["Not cited at all.", "Still not cited."])
    esc = escalation(await turn(deps, message="how do refunds work?"))
    assert esc.reason == "uncited_answer"
    versions = deps.tickets.get(esc.ticket_id).packet["policy_versions"]
    assert versions == {"refunds:1:0": VERSION, "refunds:0:0": VERSION}
