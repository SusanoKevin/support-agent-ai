"""Monitoring across conversations (log D62): one row per AI turn, no message text, and the nightly thresholds."""

from dataclasses import replace

from app.agent.llm import LLMError
from app.agent.metrics import InMemoryMetrics, TurnMetric
from app.agent.orchestrator import run_turn
from app.agent.state import AgentState
from scripts.check_metrics import MIN_TURNS, problems
from tests.test_orchestrator import C, make_deps, turn

ANSWER_MODEL = "gemini-3.8-flash"  # what FakeLLM reports for answers


def deps_with_metrics(*script, answers=None, classify_error=None, **settings):
    deps = make_deps(*script, answers=answers, classify_error=classify_error)
    settings = deps.settings.model_copy(update={"gemini_answer_model": ANSWER_MODEL, **settings})
    return replace(deps, settings=settings, metrics=InMemoryMetrics())


async def test_an_answered_turn_records_one_row_without_the_message():
    deps = deps_with_metrics(C("policy_question"))
    await turn(deps, message="how do refunds work, my email is maya@example.com")
    (row,) = deps.metrics.rows
    assert isinstance(row, TurnMetric)
    assert row.session_id == "session-0001" and row.latency_ms >= 0
    assert row.models == ("gemini-3.5-flash-lite", ANSWER_MODEL)
    assert not row.used_fallback and row.redrafts == 0
    assert row.escalation_reason is None and row.error_code is None
    assert row.cost_usd > 0
    assert "maya" not in repr(row) and "refunds work" not in repr(row)


async def test_a_rewritten_answer_and_an_escalation_are_recorded():
    deps = deps_with_metrics(C("policy_question"), answers=["No citation.", "Still none."])
    await turn(deps)
    (row,) = deps.metrics.rows
    assert row.redrafts == 1 and row.escalation_reason == "uncited_answer"


async def test_a_model_other_than_the_configured_one_counts_as_a_fallback():
    deps = deps_with_metrics(C("policy_question"), gemini_answer_model="gemini-3.5-flash-lite")
    await turn(deps)
    assert deps.metrics.rows[0].used_fallback


async def test_a_model_error_is_recorded():
    deps = deps_with_metrics(classify_error=LLMError("busy", retryable=True, code="model_unavailable"))
    await turn(deps)
    assert deps.metrics.rows[0].error_code == "model_unavailable"


async def test_a_failing_metrics_store_never_breaks_the_chat():
    class Broken:
        async def record(self, metric):
            raise RuntimeError("database down")

    deps = replace(make_deps(C("policy_question")), metrics=Broken())
    events = await turn(deps)  # turn() asserts the stream still ends with done
    assert events


async def test_no_row_while_a_person_has_the_chat():
    deps = deps_with_metrics()
    deps.sessions.save(AgentState(session_id="s1", mode="human"))
    _ = [e async for e in run_turn("s1", "hello?", deps)]
    assert deps.metrics.rows == []


# --- nightly thresholds (scripts/check_metrics.py) -------------------------------------------------------------

def summary(**overrides):
    return {"turns": MIN_TURNS, "p95_latency_ms": 4000.0, "fallback_rate": 0.05, "redraft_rate": 0.1,
            "escalation_rate": 0.3, "error_rate": 0.0, "cost_per_conversation_usd": 0.001, **overrides}


def test_healthy_traffic_has_no_problems():
    assert problems(summary()) == []


def test_each_threshold_is_reported_by_name():
    found = problems(summary(p95_latency_ms=30000.0, fallback_rate=0.9, redraft_rate=0.9, error_rate=0.5))
    assert len(found) == 4
    for name in ("p95_latency_ms", "fallback_rate", "redraft_rate", "error_rate"):
        assert any(name in p for p in found), name


def test_too_little_traffic_is_not_judged():
    assert problems(summary(turns=MIN_TURNS - 1, error_rate=1.0)) == []
    assert problems(summary(turns=0, p95_latency_ms=None, error_rate=None)) == []
