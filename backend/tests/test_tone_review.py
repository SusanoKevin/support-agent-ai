"""A second model reviews tone before an answer to an upset customer goes out (log D89, P36). `tone_gate` is a regex,
so polite sarcasm passed it. On frustrated turns only, the checker's verdict is awaited: "condescending" sends the
draft back like any failed gate. Every other verdict stays shadow-only (measure before enforce, D86), and a busy or
slow reviewer never holds the answer back: the code gates already passed it."""

import asyncio
import logging

from app.agent import checker
from app.agent.checker import Verdict
from app.agent.llm import LLMError, LLMReply, Usage
from app.events import TraceEvent
from tests.test_orchestrator import ANSWER, ANSWER_USAGE, C, escalation, make_deps, text, turn

SARCASTIC = "Well, as anyone could see, refunds are explained right here [refunds:1:0]."
OK = Verdict(ok=True)
RUDE = Verdict(ok=False, problem="condescending", reason="talks down to the customer")
CHECKER_USAGE = Usage(model="nvidia/checker", tokens_in=50, tokens_out=8)


class ScriptedChecker:
    def __init__(self, *verdicts: Verdict | Exception, delay_s: float = 0) -> None:
        self.verdicts, self.delay_s, self.drafts = list(verdicts), delay_s, []

    async def review(self, prompt: str, draft: str) -> LLMReply[Verdict]:
        self.drafts.append(draft)
        await asyncio.sleep(self.delay_s)
        verdict = self.verdicts.pop(0) if self.verdicts else OK
        if isinstance(verdict, Exception):
            raise verdict
        return LLMReply(verdict, CHECKER_USAGE)


def deps_with(fake: ScriptedChecker, *script, answers=None, timeout_s: float = 1.0):
    deps = make_deps(*script, answers=answers)
    settings = deps.settings.model_copy(update={"tone_review_timeout_s": timeout_s,
                                                "nim_checker_model": CHECKER_USAGE.model})
    return deps.__class__(**{**deps.__dict__, "checker": fake, "settings": settings})


UPSET = C("policy_question", frustrated=True)


async def test_a_condescending_draft_to_an_upset_customer_is_rewritten():
    fake = ScriptedChecker(RUDE, OK)
    reply = text(await turn(deps_with(fake, UPSET, answers=[SARCASTIC, ANSWER]), message="this is useless"))
    assert ANSWER in reply and SARCASTIC not in reply
    assert fake.drafts == [SARCASTIC, ANSWER]


async def test_two_condescending_drafts_go_to_a_person():
    fake = ScriptedChecker(RUDE, RUDE)
    events = await turn(deps_with(fake, UPSET, answers=[SARCASTIC, SARCASTIC]), message="this is useless")
    assert escalation(events).reason == "unprofessional_answer"
    assert SARCASTIC not in text(events)


async def test_other_verdicts_do_not_block():  # only tone is enforced; the rest is still measured first
    fake = ScriptedChecker(Verdict(ok=False, problem="unsupported", reason="x"))
    assert ANSWER in text(await turn(deps_with(fake, UPSET), message="this is useless"))


async def test_a_calm_customer_is_not_held_for_review():
    fake = ScriptedChecker(RUDE, delay_s=5)
    events = await asyncio.wait_for(turn(deps_with(fake, C("policy_question"))), timeout=1)
    assert text(events) == ANSWER  # the verdict only goes to the shadow log
    await checker.cancel_pending()


async def test_a_busy_reviewer_lets_the_checked_answer_through(caplog):
    fake = ScriptedChecker(LLMError("busy", retryable=True, code="rate_limited"))
    with caplog.at_level(logging.WARNING, logger="app.agent.checker"):
        assert ANSWER in text(await turn(deps_with(fake, UPSET), message="this is useless"))
    assert "rate_limited" in caplog.text


async def test_a_slow_reviewer_is_not_waited_for(caplog):
    fake = ScriptedChecker(RUDE, delay_s=5)
    with caplog.at_level(logging.WARNING, logger="app.agent.checker"):
        events = await asyncio.wait_for(turn(deps_with(fake, UPSET, timeout_s=0.05), message="ugh"), timeout=1)
    assert ANSWER in text(events) and "timeout" in caplog.text


async def test_the_review_is_counted_in_the_trace():
    events = await turn(deps_with(ScriptedChecker(OK), UPSET), message="this is useless")
    traced = [e for e in events if isinstance(e, TraceEvent) and e.step == "respond"]
    assert traced and "nvidia/checker" in (traced[0].model or "")
    assert traced[0].tokens_in >= CHECKER_USAGE.tokens_in


async def test_a_review_is_not_counted_as_a_fallback_or_a_redraft():  # monitoring (D62) reads the same usage
    deps = deps_with(ScriptedChecker(OK), UPSET)
    same_models = deps.settings.model_copy(update={"gemini_answer_model": ANSWER_USAGE.model})
    deps = deps.__class__(**{**deps.__dict__, "settings": same_models})  # the fakes' models are the configured ones
    await turn(deps, message="this is useless")
    (row,) = deps.metrics.rows
    assert not row.used_fallback and row.redrafts == 0 and CHECKER_USAGE.model in row.models


async def test_without_a_checker_upset_turns_are_answered_as_before():
    assert ANSWER in text(await turn(make_deps(UPSET), message="this is useless"))
