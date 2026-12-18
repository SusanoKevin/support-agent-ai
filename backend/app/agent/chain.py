"""A backup model provider for when Gemini is busy or slow (log D66).

`ChainLLM` tries each provider in order. A retryable failure (busy, timeout, unreadable label) moves to the
next one and benches the failed provider for `cooldown_s`, so later customers do not wait on it too.
`NimLLM` is NVIDIA NIM's OpenAI-style chat API behind the same `LLM` protocol, so every guard and gate runs
on its answers exactly as on Gemini's.
"""

import json
import re
import time
from collections.abc import Awaitable, Callable

import httpx
from pydantic import ValidationError

from app.agent.llm import (
    CLASSIFY_SYSTEM, LLM, RETRYABLE_STATUS, Classification, LLMError, LLMReply, Usage, network_error, timeout_error,
)

NIM_URL = "https://integrate.api.nvidia.com/v1"
NIM_MAX_TOKENS = 1024
THINK = re.compile(r"<think>.*?</think>", re.DOTALL)  # some open models write their reasoning inline
JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
LABEL_SCHEMA = Classification.model_json_schema()
# The classifier is also told the shape in words, and the reply is still validated: the schema setting is honoured
# by the models tried so far (log D88), but a model that ignores it should fail as bad output, not crash.
SCHEMA_HINT = (
    "\nReply with one JSON object only, no other text, with these keys: intent (one of "
    + ", ".join(Classification.model_fields["intent"].annotation.__args__)
    + "), disputes_previous_answer (bool), email (string or null), last4 (string or null), "
    "amount_usd (number or null), charge_ref (string or null), search_query (string), pressure (bool), "
    "abusive (bool), frustrated (bool), asks_ticket_status (bool), no_card (bool)."
)


class NimLLM:
    def __init__(self, api_key: str, model: str, timeout_s: float) -> None:
        if not api_key:
            raise ValueError("NVIDIA_API_KEY is not set")
        self._client = httpx.AsyncClient(base_url=NIM_URL, timeout=timeout_s,
                                         headers={"Authorization": f"Bearer {api_key}"})
        self._model = model
        self._timeout_s = timeout_s

    async def _chat(self, system: str, prompt: str, temperature: float,
                    schema: dict | None = None) -> tuple[str, Usage]:
        # Reasoning off: the large Nemotron models otherwise spend the whole allowance thinking (log D86).
        body = {"model": self._model, "temperature": temperature, "max_tokens": NIM_MAX_TOKENS,
                "chat_template_kwargs": {"enable_thinking": False},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        if schema is not None:  # structured output: the reply must match the schema (log D88, P35)
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "reply", "schema": schema}}
        try:
            response = await self._client.post("/chat/completions", json=body)
        except httpx.TimeoutException as exc:  # first: timeouts are TransportErrors
            raise timeout_error(self._timeout_s) from exc
        except httpx.TransportError as exc:
            raise network_error(exc) from exc
        if response.status_code != 200:
            code = "rate_limited" if response.status_code == 429 else "model_unavailable"
            raise LLMError(f"NIM error {response.status_code}",
                           retryable=response.status_code in RETRYABLE_STATUS, code=code)
        data = response.json()
        text = THINK.sub("", data["choices"][0]["message"].get("content") or "").strip()
        usage = data.get("usage") or {}
        return text, Usage(model=self._model, tokens_in=usage.get("prompt_tokens", 0),
                           tokens_out=usage.get("completion_tokens", 0))

    async def classify(self, message: str, recent_turns: str) -> LLMReply[Classification]:
        prompt = f"Recent turns:\n{recent_turns or '(none)'}\n\nLatest customer message:\n{message}"
        text, usage = await self._chat(CLASSIFY_SYSTEM + SCHEMA_HINT, prompt, 0.0, LABEL_SCHEMA)
        match = JSON_OBJECT.search(text)
        try:
            label = Classification.model_validate(json.loads(match.group(0) if match else "{}"))
        except (ValidationError, json.JSONDecodeError) as exc:
            raise LLMError("Classifier returned invalid JSON", retryable=True, code="model_bad_output") from exc
        return LLMReply(label, usage)

    async def generate(self, system: str, prompt: str) -> LLMReply[str]:
        text, usage = await self._chat(system, prompt, 0.2)
        return LLMReply(text, usage)


class ChainLLM:
    def __init__(self, providers: list[LLM], cooldown_s: float,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._providers = providers
        self._cooldown_s = cooldown_s
        self._clock = clock
        self._benched_until = [0.0] * len(providers)

    async def _first_success(self, call: Callable[[LLM], Awaitable[LLMReply]]) -> LLMReply:
        now = self._clock()
        ready = [i for i, until in enumerate(self._benched_until) if until <= now]
        error: LLMError | None = None
        for i in ready or range(len(self._providers)):  # all benched: try them anyway rather than fail untried
            try:
                return await call(self._providers[i])
            except LLMError as exc:
                if not exc.retryable:
                    raise
                self._benched_until[i] = self._clock() + self._cooldown_s
                error = exc
        raise error

    async def classify(self, message: str, recent_turns: str) -> LLMReply[Classification]:
        return await self._first_success(lambda p: p.classify(message, recent_turns))

    async def generate(self, system: str, prompt: str) -> LLMReply[str]:
        return await self._first_success(lambda p: p.generate(system, prompt))
