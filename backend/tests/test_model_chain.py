"""Gemini first, NVIDIA NIM as the backup (log D66). No network calls: fake providers and a mock HTTP server."""

import json

import httpx
import pytest

from app.agent.chain import ChainLLM, NimLLM
from app.agent.llm import Classification, LLMError, LLMReply, Usage


class Provider:
    """A fake model: answers with its own name, or raises the errors it is given, one per call."""

    def __init__(self, name: str, errors: list[LLMError | None] | None = None) -> None:
        self.name = name
        self.errors = list(errors or [])
        self.calls = 0

    def _next(self) -> None:
        self.calls += 1
        error = self.errors.pop(0) if self.errors else None
        if error is not None:
            raise error

    async def classify(self, message: str, recent_turns: str) -> LLMReply[Classification]:
        self._next()
        return LLMReply(Classification(intent="other"), Usage(model=self.name))

    async def generate(self, system: str, prompt: str) -> LLMReply[str]:
        self._next()
        return LLMReply(self.name, Usage(model=self.name))


def busy() -> LLMError:
    return LLMError("busy", retryable=True, code="model_unavailable")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_primary_answers_when_healthy():
    gemini, nim = Provider("gemini"), Provider("nim")
    reply = await ChainLLM([gemini, nim], cooldown_s=60).generate("s", "p")
    assert reply.value == "gemini" and nim.calls == 0


@pytest.mark.parametrize("error", [busy(), LLMError("slow", retryable=True, code="model_timeout"),
                                   LLMError("bad json", retryable=True, code="model_bad_output")])
async def test_retryable_failure_moves_to_the_backup(error):
    gemini, nim = Provider("gemini", [error]), Provider("nim")
    reply = await ChainLLM([gemini, nim], cooldown_s=60).classify("m", "")
    assert reply.usage.model == "nim"


async def test_failed_provider_is_skipped_until_its_cooldown_ends():
    clock = Clock()
    gemini, nim = Provider("gemini", [busy()]), Provider("nim")
    chain = ChainLLM([gemini, nim], cooldown_s=60, clock=clock)
    await chain.generate("s", "p")
    clock.now = 30
    assert (await chain.generate("s", "p")).value == "nim" and gemini.calls == 1
    clock.now = 61
    assert (await chain.generate("s", "p")).value == "gemini"


async def test_when_every_provider_is_cooling_down_they_are_still_tried_in_order():
    gemini, nim = Provider("gemini", [busy(), None]), Provider("nim", [busy()])
    chain = ChainLLM([gemini, nim], cooldown_s=60, clock=Clock())
    with pytest.raises(LLMError):
        await chain.generate("s", "p")
    assert (await chain.generate("s", "p")).value == "gemini"


async def test_non_retryable_error_is_not_hidden_by_the_backup():
    gemini, nim = Provider("gemini", [LLMError("bad key", retryable=False, code="model_unavailable")]), Provider("nim")
    with pytest.raises(LLMError, match="bad key"):
        await ChainLLM([gemini, nim], cooldown_s=60).generate("s", "p")
    assert nim.calls == 0


# --- NIM adapter ------------------------------------------------------------

def nim_with(handler) -> NimLLM:
    nim = NimLLM("nvapi-test", "nvidia/test-model", timeout_s=5)
    nim._client = httpx.AsyncClient(base_url="https://nim.test/v1", transport=httpx.MockTransport(handler))
    return nim


def chat_reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                     "usage": {"prompt_tokens": 12, "completion_tokens": 3}})


async def test_nim_answer_drops_reasoning_and_reports_usage():
    nim = nim_with(lambda request: chat_reply("<think>hmm</think> Up to $50 [refunds:1:0]."))
    reply = await nim.generate("system", "prompt")
    assert reply.value == "Up to $50 [refunds:1:0]."
    assert reply.usage == Usage(model="nvidia/test-model", tokens_in=12, tokens_out=3)


async def test_nim_classifier_reads_json_even_inside_extra_text():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return chat_reply('Sure: {"intent": "refund_request", "amount_usd": 30}')

    label = (await nim_with(handler).classify("refund $30 please", "")).value
    assert (label.intent, label.amount_usd) == ("refund_request", 30)
    assert "JSON" in seen["messages"][0]["content"]


async def test_nim_classifier_asks_for_the_label_schema_and_answers_do_not():  # P35 (log D88)
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return chat_reply('{"intent": "wants_human"}')

    nim = nim_with(handler)
    await nim.classify("talk to a person", "")
    await nim.generate("system", "prompt")
    schema = bodies[0]["response_format"]
    assert schema["type"] == "json_schema"
    assert schema["json_schema"]["schema"] == Classification.model_json_schema()
    assert "response_format" not in bodies[1]


async def test_nim_malformed_label_is_a_retryable_bad_output():
    with pytest.raises(LLMError) as err:
        await nim_with(lambda request: chat_reply("I think it's a refund")).classify("m", "")
    assert (err.value.code, err.value.retryable) == ("model_bad_output", True)


@pytest.mark.parametrize(("status", "retryable"), [(503, True), (429, True), (401, False)])
async def test_nim_http_errors_map_to_llm_errors(status, retryable):
    with pytest.raises(LLMError) as err:
        await nim_with(lambda request: httpx.Response(status)).generate("s", "p")
    assert err.value.retryable is retryable


async def test_nim_timeout_is_a_retryable_timeout():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(LLMError) as err:
        await nim_with(handler).generate("s", "p")
    assert err.value.code == "model_timeout"


def test_nim_needs_a_key():
    with pytest.raises(ValueError):
        NimLLM("", "nvidia/test-model", timeout_s=5)


# --- wiring -----------------------------------------------------------------

def test_without_an_nvidia_key_the_agent_uses_gemini_alone():
    from app.agent.llm import GeminiLLM
    from app.main import build_llm
    from app.config import Settings
    llm = build_llm(Settings(_env_file=None, gemini_api_key="g", nvidia_api_key=""))
    assert isinstance(llm, GeminiLLM)


def test_with_an_nvidia_key_gemini_gets_a_shorter_limit_and_nim_backs_it_up():
    from app.agent.llm import GeminiLLM
    from app.main import PRIMARY_TIMEOUT_WITH_BACKUP_S, build_llm
    from app.config import Settings
    llm = build_llm(Settings(_env_file=None, gemini_api_key="g", nvidia_api_key="nvapi-x"))
    gemini, nim = llm._providers
    assert isinstance(gemini, GeminiLLM) and isinstance(nim, NimLLM)
    assert gemini._timeout_s == PRIMARY_TIMEOUT_WITH_BACKUP_S < Settings(_env_file=None).llm_timeout_s
    assert nim._model == "nvidia/nemotron-3-ultra-550b-a55b"  # bolt moved to checking (log D86)


def test_backup_model_has_a_price_entry():
    from app.agent.pricing import PRICES_USD_PER_M
    assert "nvidia/nemotron-3.5-bolt-e4b" in PRICES_USD_PER_M
