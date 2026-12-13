"""A second model reviews each answer after the code gates pass, in shadow mode: it records a verdict and never
changes what the customer sees (log D86). Nemotron Ultra becomes the backup writer and classifier, with its
reasoning turned off; bolt, the best fast checker in the scoring, becomes the checker."""

import asyncio
import json
import logging

import httpx

from app.agent import checker
from app.agent.chain import SCHEMA_HINT, NimLLM
from app.agent.checker import NimChecker, Verdict
from app.agent.llm import Classification, LLMError, LLMReply, Usage
from app.config import Settings
from tests.test_orchestrator import ANSWER, C, make_deps, text, turn


def test_the_backup_classifier_is_asked_for_every_label():
    # The hint left out abusive, frustrated and asks_ticket_status, so no NIM model ever set them (L56).
    for name in Classification.model_fields:
        assert name in SCHEMA_HINT


def _nim(handler, model="nvidia/test-model") -> NimLLM:
    nim = NimLLM("nvapi-test", model, timeout_s=5)
    nim._client = httpx.AsyncClient(base_url="https://nim.test/v1", transport=httpx.MockTransport(handler))
    return nim


def _reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                     "usage": {"prompt_tokens": 9, "completion_tokens": 4}})


async def test_nim_requests_turn_reasoning_off():
    # With reasoning on, the large Nemotron models spend the whole output allowance thinking and return no text.
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return _reply("fine")

    await _nim(handler).generate("s", "p")
    assert seen["chat_template_kwargs"] == {"enable_thinking": False}


async def test_the_checker_reads_a_verdict():
    nim = _nim(lambda r: _reply('{"ok": false, "problem": "action_claim", "reason": "says it filed"}'))
    reply = await NimChecker(nim).review("answer prompt", "I filed it [refunds:1:0].")
    assert reply.value == Verdict(ok=False, problem="action_claim", reason="says it filed")
    assert reply.usage == Usage(model="nvidia/test-model", tokens_in=9, tokens_out=4)


async def test_an_unreadable_verdict_is_a_bad_output():
    try:
        await NimChecker(_nim(lambda r: _reply("looks fine to me"))).review("p", "d")
    except LLMError as exc:
        assert exc.code == "model_bad_output"
    else:
        raise AssertionError("expected LLMError")


class FakeChecker:
    def __init__(self, verdict: Verdict | None = None, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self._verdict, self._error = verdict, error

    async def review(self, prompt: str, draft: str) -> LLMReply[Verdict]:
        self.calls.append((prompt, draft))
        if self._error:
            raise self._error
        return LLMReply(self._verdict, Usage(model="nvidia/checker"))


def _with_checker(fake: FakeChecker, **kwargs):
    deps = make_deps(C("policy_question"), **kwargs)
    return deps.__class__(**{**deps.__dict__, "checker": fake})


async def test_the_checker_sees_the_masked_prompt_and_the_sent_answer():
    fake = FakeChecker(Verdict(ok=True, problem="none", reason=""))
    deps = _with_checker(fake)
    assert text(await turn(deps, message="I'm maya@example.com, how long do refunds take?")) == ANSWER
    await checker.drain()
    (prompt, draft), = fake.calls
    assert draft == ANSWER and "maya@example.com" not in prompt and "how long do refunds take" in prompt


async def test_a_flag_is_logged_and_the_customer_still_gets_the_answer(caplog):
    fake = FakeChecker(Verdict(ok=False, problem="unsupported", reason="not in the excerpt"))
    with caplog.at_level(logging.INFO, logger="app.agent.checker"):
        assert text(await turn(_with_checker(fake))) == ANSWER
        await checker.drain()
    assert "flagged" in caplog.text and "unsupported" in caplog.text
    # Warning, not info: the server only shows warnings from app loggers, and the flags are the record (D86).
    assert any(r.levelname == "WARNING" and "flagged" in r.getMessage() for r in caplog.records)


async def test_a_failing_checker_changes_nothing(caplog):
    fake = FakeChecker(error=LLMError("busy", retryable=True, code="rate_limited"))
    with caplog.at_level(logging.INFO, logger="app.agent.checker"):
        assert text(await turn(_with_checker(fake))) == ANSWER
        await checker.drain()
    assert any(r.levelname == "WARNING" and "rate_limited" in r.getMessage() for r in caplog.records)


async def test_the_checker_does_not_delay_the_reply():
    class Slow(FakeChecker):
        async def review(self, prompt, draft):
            await asyncio.sleep(5)

    events = await asyncio.wait_for(turn(_with_checker(Slow())), timeout=1)
    assert text(events) == ANSWER
    await checker.cancel_pending()


def test_wiring_ultra_backup_and_super_vl_checker():  # bolt degraded at NVIDIA, Super VL scored best (log D92)
    from app.main import build_checker, build_llm
    settings = Settings(_env_file=None, gemini_api_key="g", nvidia_api_key="nvapi-x")
    assert build_llm(settings)._providers[1]._model == "nvidia/nemotron-3-ultra-550b-a55b"
    assert build_checker(settings)._nim._model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert build_checker(Settings(_env_file=None, gemini_api_key="g", nvidia_api_key="")) is None
    assert build_checker(Settings(_env_file=None, nvidia_api_key="nvapi-x", nim_checker_model="")) is None


def test_both_nim_models_have_a_price_entry():
    from app.agent.pricing import PRICES_USD_PER_M
    assert {"nvidia/nemotron-3-ultra-550b-a55b", "nvidia/nemotron-3.5-super-vl-120b-a12b"} <= set(PRICES_USD_PER_M)
