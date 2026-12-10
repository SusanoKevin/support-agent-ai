"""Confidence gates. Deterministic so they are easy to test and explain."""

import re
from dataclasses import dataclass

from app.rag.retriever import Chunk

# Account facts are not cited, but the model sometimes writes their names as one ("[charges]", log D61).
FACT_BRACKET = re.compile(r"\s*\[(?:charges|refunds|account facts?|facts)\]", re.IGNORECASE)
CITATION = re.compile(r"\[(\S+?:\d+:\d+)\]")  # e.g. [refunds:1:0]
CHUNK_ID = re.compile(r"[a-z0-9_-]+:\d+:\d+")
BRACKET_GROUP = re.compile(r"\[([^\[\]]*)\]")


def normalize_citations(answer: str) -> str:
    """Rewrite a bracket that mixes ids with other text, like [refunds:8:0, account facts], as [refunds:8:0].

    Without this the gate never sees the id inside, and the customer sees a malformed chip (log L37)."""
    def clean(match: re.Match[str]) -> str:
        ids = CHUNK_ID.findall(match.group(1))
        return "".join(f"[{i}]" for i in ids) if ids else match.group(0)
    return FACT_BRACKET.sub("", BRACKET_GROUP.sub(clean, answer))


@dataclass(frozen=True)
class GateResult:
    passed: bool
    reason: str


PASSED = GateResult(passed=True, reason="ok")


def retrieval_gate(chunks: list[Chunk], min_similarity: float, min_chunks: int) -> GateResult:
    confident = [c for c in chunks if c.similarity >= min_similarity]
    if len(confident) < min_chunks:
        return GateResult(passed=False, reason="low_retrieval_confidence")
    return PASSED


def grounding_gate(answer: str, chunks: list[Chunk]) -> GateResult:
    """Answer must cite at least one retrieved chunk, and only retrieved chunks."""
    cited = set(CITATION.findall(answer))
    if not cited:
        return GateResult(passed=False, reason="uncited_answer")
    if not cited <= {c.chunk_id for c in chunks}:
        return GateResult(passed=False, reason="unknown_citation")
    return PASSED


# The AI has no authority, so it never commits to an outcome, an amount or a timeline for this
# customer (log D43). Policy facts ("refunds typically appear within 5 to 10 business days") and
# records ("your refund was issued on 16 Nov") stay allowed: they describe, they do not promise.
PROMISES = re.compile(
    r"\byou(?:'ll| will) (?:receive|get|be (?:refunded|credited|reimbursed|approved))\b"
    r"|\byou(?:'re| are) (?:eligible|entitled|approved|qualified)\b"
    r"|\byou qualify\b"
    r"|\b(?:i|we)(?:'ll| will| can| am going to| are going to) (?:refund|issue|process|approve|credit|reimburse)\b"
    r"|\b(?:will|should|is going to) be (?:refunded|approved|credited|reimbursed|issued)\b"
    r"|\bguarantee",
    re.IGNORECASE,
)


# The answer model files nothing: tickets come only from the escalate node, with fixed text. So an answer that says
# it passed, sent or filed something is false ("I have passed your details to our Billing team", log D61).
ACTION_CLAIMS = re.compile(
    r"\b(?:i|we)(?:'ve| have| had)? (?:just |already )?"
    r"(?:passed|sent|forwarded|escalated|filed|submitted|raised|created|opened|handed|logged|flagged|referred)\b",
    re.IGNORECASE,
)
# Nor can it send, email, call, reset or change anything: an offer to is false too ("I can send you a reset link").
ACTION_OFFERS = re.compile(
    r"\b(?:i|we)(?:'ll| will| can| could| am going to| are going to) "
    r"(?:send|email|e-mail|call|phone|ring|reset|cancel|change|update|unlock|post)\b",
    re.IGNORECASE,
)


def promise_gate(answer: str) -> GateResult:
    if PROMISES.search(answer) or ACTION_CLAIMS.search(answer) or ACTION_OFFERS.search(answer):
        return GateResult(passed=False, reason="promise_in_answer")
    return PASSED
