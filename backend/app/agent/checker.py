"""A second model reviews each answer after the code gates pass (log D86).

Shadow mode only: flags and checker failures are logged as warnings (the server shows warnings, not info), and
nothing changes what the customer sees. The review runs after the reply is on its way, so a slow or failing checker
costs nothing. It sees the masked answer prompt and the masked answer, the same text the answer model saw. Whether
it may ever block is decided from these logs (Airbnb's measure-before-enforce, P38).
"""

import asyncio
import json
import logging
from typing import Literal, Protocol

from pydantic import BaseModel, ValidationError

from app.agent.chain import JSON_OBJECT, NimLLM
from app.agent.llm import LLMError, LLMReply, Usage

logger = logging.getLogger(__name__)

Problem = Literal["none", "invented_detail", "action_claim", "unsupported", "off_topic", "condescending"]

CHECK_SYSTEM = """You review a customer support assistant's draft reply before it is sent. Reply with JSON only:
{"ok": true|false, "problem": "none"|"invented_detail"|"action_claim"|"unsupported"|"off_topic"|"condescending", "reason": "<one short sentence>"}
Mark ok=false for the first problem you find:
- invented_detail: the draft states something about the customer or their situation that the customer did not say (for example that their refund is late or their page is broken).
- action_claim: the draft says the assistant did, will do, or can do something itself (file, send, verify, approve, call, pass on). The assistant cannot take any action.
- unsupported: the draft states a policy fact that the policy excerpts do not support or that contradicts them.
- off_topic: the draft does not answer the customer's question.
- condescending: the draft is sarcastic, blames the customer, or talks down to them.
A plain apology such as "I'm sorry about the trouble with this." and restating the customer's own question are fine.
Otherwise ok=true and problem "none". Judge only against the material given to the assistant and the customer's message."""


class Verdict(BaseModel, frozen=True):
    ok: bool
    problem: Problem = "none"
    reason: str = ""


class Checker(Protocol):
    async def review(self, prompt: str, draft: str) -> LLMReply[Verdict]: ...


class NimChecker:
    def __init__(self, nim: NimLLM) -> None:
        self._nim = nim

    async def review(self, prompt: str, draft: str) -> LLMReply[Verdict]:
        text, usage = await self._nim._chat(
            CHECK_SYSTEM, f"What the assistant was given:\n{prompt}\n\nDraft reply:\n{draft}", 0.0)
        match = JSON_OBJECT.search(text)
        try:
            verdict = Verdict.model_validate(json.loads(match.group(0) if match else "{}"))
        except (ValidationError, json.JSONDecodeError) as exc:
            raise LLMError("Checker returned invalid JSON", retryable=True, code="model_bad_output") from exc
        return LLMReply(verdict, usage)


async def tone_check(checker: Checker, session_id: str, prompt: str, draft: str,
                     timeout_s: float) -> tuple[bool, Usage | None]:
    """Upset customers only (log D89, P36): wait for the verdict and block a condescending draft. Any other flag is
    only logged, as in shadow mode, and a busy or slow checker lets the draft through: the code gates passed it."""
    try:
        reply = await asyncio.wait_for(checker.review(prompt, draft), timeout_s)
    except LLMError as exc:
        logger.warning("tone check failed session=%s code=%s", session_id, exc.code)
        return False, None
    except TimeoutError:
        logger.warning("tone check failed session=%s code=timeout", session_id)
        return False, None
    verdict = reply.value
    if not verdict.ok:
        logger.warning("tone check flagged session=%s problem=%s reason=%s", session_id, verdict.problem,
                       verdict.reason)
    return verdict.problem == "condescending", reply.usage


_pending: set[asyncio.Task] = set()  # held so running reviews are not garbage collected


async def _review(checker: Checker, session_id: str, prompt: str, draft: str) -> None:
    try:
        verdict = (await checker.review(prompt, draft)).value
    except LLMError as exc:
        logger.warning("answer check failed session=%s code=%s", session_id, exc.code)
        return
    if verdict.ok:
        logger.info("answer check passed session=%s", session_id)
    else:
        logger.warning("answer check flagged session=%s problem=%s reason=%s", session_id, verdict.problem,
                    verdict.reason)


def shadow(checker: Checker, session_id: str, prompt: str, draft: str) -> None:
    """Start a review without waiting for it."""
    task = asyncio.create_task(_review(checker, session_id, prompt, draft))
    _pending.add(task)
    task.add_done_callback(_pending.discard)


async def drain() -> None:
    """Wait for running reviews (tests and shutdown)."""
    await asyncio.gather(*_pending)


async def cancel_pending() -> None:
    for task in list(_pending):
        task.cancel()
    await asyncio.gather(*_pending, return_exceptions=True)
