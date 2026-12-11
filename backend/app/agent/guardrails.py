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


# Code decides when the account is needed and sends the fixed identity ask itself; a model draft that asks for an
# email or card digits is rejected (log D75: it asked for card details about a page that would not load, L53).
IDENTITY_ASK = re.compile(
    r"\b(?:i(?:'d| would)? need|provide|share|confirm|send (?:me|us)|give (?:me|us)|tell (?:me|us)|what(?:'s| is) your)\b"
    r"[^.?!]{0,60}?\b(?:e-?mail|last (?:4|four)|card (?:number|digits|details)|\d+ digits)",
    re.IGNORECASE,
)


def identity_ask_gate(answer: str) -> GateResult:
    if IDENTITY_ASK.search(answer):
        return GateResult(passed=False, reason="identity_ask_in_answer")
    return PASSED


# The agent stays professional at all times, also with a rude customer (log D79): no emoji or exclamation marks,
# no slang or swearing, nothing that talks down to the customer. The prompts ask for this; the gate enforces it.
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
UNPROFESSIONAL = re.compile(
    r"\b(?:yeah|yep|yup|nope|gonna|wanna|gotta|lol|haha|omg|awesome|no worries|no problemo|great news|"
    r"damn|hell|crap|shit\w*|fuck\w*|bloody|stupid|dumb|idiot\w*|calm down|relax|chill|"
    r"as i (?:already )?(?:said|told you|mentioned)|like i said|obviously|clearly you)\b",
    re.IGNORECASE,
)


# Acknowledge the trouble, not the feeling (log D81): customers rate a bot that names their emotions as less
# competent (USF 2026, MIS Quarterly). "I'm sorry about the trouble with the billing page." passes.
NAMES_FEELINGS = re.compile(
    r"\bi (?:completely |totally |really |fully )?understand (?:how you(?:'re| are)? feel\w*|your frustration|"
    r"(?:that |why )?(?:this|it) (?:is|must be|has been|can be) (?:\w+ ){0,2}(?:frustrating|upsetting|annoying|stressful))"
    r"|\bi can (?:see|tell|hear|imagine|sense) (?:that |how |why )?(?:you(?:'re| are) (?:\w+ )?"
    r"(?:frustrated|upset|angry|annoyed)|(?:this|it) (?:is|must be) (?:\w+ )?(?:frustrating|upsetting)|"
    r"(?:\w+ )?(?:frustrating|upsetting|annoying|stressful))"
    r"|\b(?:frustrating|upsetting|annoying|stressful) for you\b|\bhow you feel\b|\byour frustration\b",
    re.IGNORECASE,
)


def tone_gate(answer: str) -> GateResult:
    if ("!" in answer or EMOJI.search(answer) or UNPROFESSIONAL.search(answer)
            or NAMES_FEELINGS.search(answer)):
        return GateResult(passed=False, reason="unprofessional_answer")
    return PASSED


# --- details the model was never given (log D85) -----------------------------
# Every number, link and email in an answer must appear in what the model was given: the policy excerpts, the
# customer's messages or their account facts. Formatting may differ ("$87.00" for 87.0, "5" for "05").

LIST_MARKER = re.compile(r"(?m)^\s*\d+[.)]\s+")
DETAIL_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
DETAIL_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
DETAIL_URL = re.compile(r"https?://[^\s<>()\"'\]]+")


def _number(raw: str) -> str:
    n = raw.replace(",", "")
    n = re.sub(r"\.0+$", "", n)  # 87.00 -> 87
    return n.lstrip("0") or "0"  # 05 -> 5


def unsupported_details(answer: str, sources: str) -> list[str]:
    """Numbers, links and emails in the answer that the sources do not contain, in the order found."""
    text = LIST_MARKER.sub("", CITATION.sub(" ", answer))
    lowered = sources.lower()
    missing = [u.rstrip(".,;:!?") for u in DETAIL_URL.findall(text) if u.rstrip(".,;:!?").lower() not in lowered]
    text = DETAIL_URL.sub(" ", text)
    missing += [e for e in DETAIL_EMAIL.findall(text) if e.lower() not in lowered]
    known = {_number(n) for n in DETAIL_NUMBER.findall(sources)}
    missing += [n for n in DETAIL_NUMBER.findall(DETAIL_EMAIL.sub(" ", text)) if _number(n) not in known]
    return missing


def detail_gate(answer: str, sources: str) -> GateResult:
    return GateResult(passed=False, reason="unsupported_detail") if unsupported_details(answer, sources) else PASSED


# --- acknowledgements in the customer's own terms (log D84) --------------------
# An opening apology or restatement ("I understand you...") may only repeat what the customer said. A detail they
# never gave ("your refund hasn't arrived") is a made-up fact, so the sentence is dropped and the fixed calm line
# is used instead. Strict on purpose: dropping an accurate restatement costs nothing, keeping an invented one does.

ACK_FILLER = frozenset({"sorry", "about", "trouble", "problem", "issue", "still", "this", "that", "with", "your",
                        "youre", "have", "been", "isnt", "hasnt", "havent", "there", "really", "very", "here",
                        "apologise", "apologize", "apologies", "having", "understand", "hear", "want", "know",
                        "asking", "looking", "trying", "wondering", "would", "like", "about", "will", "cannot",
                        "unable", "does", "doesnt", "dont", "wont", "cant", "didnt", "able", "getting", "again",
                        "after", "when", "what", "where", "which", "they", "were", "was"})
ACK_OPENING = re.compile(r"sorry|apolog|^\s*(?:i\s+(?:understand|hear|see)|you|your)\b", re.IGNORECASE)
FIRST_SENTENCE = re.compile(r"^(.+?[.?])(?:\s+|$)", re.DOTALL)
DIGIT_WORDS = {"1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven",
               "8": "eight", "9": "nine", "10": "ten", "30": "thirty", "60": "sixty", "90": "ninety"}


def _words(text: str) -> list[str]:
    text = re.sub(r"\d+", lambda m: f" {DIGIT_WORDS.get(m.group(), m.group())} ", text.lower())
    return [w.replace("'", "") for w in re.findall(r"[a-z0-9']+", text)]


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[:-len(suffix)]
            break
    return word[:-1] if len(word) >= 4 and word[-1] == word[-2] else word


def drop_invented_ack(answer: str, message: str) -> str:
    """Remove an opening apology or restatement that adds words the customer never used; keep the rest as written."""
    match = FIRST_SENTENCE.match(answer.strip())
    if not match or CITATION.search(match.group(1)) or not ACK_OPENING.search(match.group(1)):
        return answer
    said = {_stem(w) for w in _words(message) if len(w) >= 3}

    def given(word: str) -> bool:  # the same word in another form counts: find/finding, log/logging, charge/charged
        root = _stem(word)
        return word in ACK_FILLER or root in said or (len(root) >= 5 and any(root[:5] == s[:5] for s in said))

    if all(given(w) for w in _words(match.group(1)) if len(w) >= 4):
        return answer
    rest = answer.strip()[match.end():].strip()
    return rest or answer


# --- rewording fixed replies (log D67) ---------------------------------------
# The model may reword a few safe fixed replies to fit the conversation. It may change the voice, never the
# content: anything it adds that the fixed text did not say is rejected, and the fixed text is sent instead.

REWORD_MIN_CHARS = 300  # a short fixed reply may still grow a friendly sentence
NUMBER = re.compile(r"\d+")
NUMBER_WORDS = {"1": "one", "2": "two", "3": "three", "4": "four", "5": "five"}
EMAIL_OR_LINK = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|https?://|www\.", re.IGNORECASE)
# Words that state or offer something about the account. Allowed only if the fixed text already used them.
CLAIM_WORDS = re.compile(r"\b(?:verif(?:ied|y)|approv\w*|refund\w*|ticket\w*|password|pin|locked|security team"
                         r"|call|phone|plan|charge\w*)\b", re.IGNORECASE)
# A capitalised word mid-sentence that the fixed text lacks is a name, often guessed from the email ("Thanks, Maya").
MID_SENTENCE_NAME = re.compile(r"(?<![.!?]\s)(?<!^)\b[A-Z][a-z]+\b")
# Saying which detail was wrong would confirm whether the email has an account (log D59).
WHICH_DETAIL = re.compile(
    r"\b(?:email|address|digits?|card|number)\b[^.!?]{0,40}?\b(?:wrong|incorrect|invalid|not right|"
    r"(?:does|do|did)(?:n't| not) match)"
    r"|\b(?:wrong|incorrect|invalid)\s+(?:email|address|digits?|card|number)\b",
    re.IGNORECASE,
)


def reword_gate(fixed: str, reworded: str) -> GateResult:
    """Pass only a rewording that keeps the fixed reply's content and adds nothing to it."""
    failed = GateResult(passed=False, reason="reword_rejected")
    lowered, fixed_lower = reworded.lower(), fixed.lower()
    if not reworded.strip() or len(reworded) > max(2 * len(fixed), REWORD_MIN_CHARS) or "[" in reworded:
        return failed
    if any(m not in fixed for m in EMAIL_OR_LINK.findall(reworded)):
        return failed
    numbers = set(NUMBER.findall(fixed))
    if not set(NUMBER.findall(reworded)) <= numbers:
        return failed
    if any(n not in NUMBER.findall(reworded) and NUMBER_WORDS.get(n, n) not in lowered for n in numbers):
        return failed
    if any(m.lower() not in fixed_lower for m in CLAIM_WORDS.findall(reworded)):
        return failed
    if any(name not in fixed for name in MID_SENTENCE_NAME.findall(reworded)):
        return failed
    if WHICH_DETAIL.search(reworded) or not promise_gate(reworded).passed or not tone_gate(reworded).passed:
        return failed
    return PASSED
