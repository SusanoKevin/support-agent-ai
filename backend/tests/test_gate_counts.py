"""How often each answer check fires (log D90, P38). Every draft a gate sends back is recorded on the turn's metric
row by reason, so the nightly runs and /status show a gate that starts over-blocking after a prompt or model change.
Only reasons are stored: no message text, as for the rest of the row (D62)."""

from app.agent.checker import Verdict
from app.agent.metrics import gate_counts
from scripts.live_eval import summarize as live_summary
from scripts.sim_eval import summarize as sim_summary
from tests.test_orchestrator import ANSWER, C, make_deps, turn
from tests.test_status import NOW, row
from tests.test_tone_review import UPSET, ScriptedChecker, deps_with

PROMISE = "You'll get your $30 back [refunds:1:0]."
UNCITED = "Refunds take a few days."
RUDE = Verdict(ok=False, problem="condescending", reason="x")


async def blocks(deps, message: str = "customer message") -> tuple[str, ...]:
    await turn(deps, message=message)
    return deps.metrics.rows[-1].gate_blocks


async def test_a_clean_answer_records_no_blocks():
    assert await blocks(make_deps(C("policy_question"))) == ()


async def test_each_failed_draft_is_recorded_by_its_reason():
    deps = make_deps(C("policy_question"), answers=[PROMISE, UNCITED])
    assert await blocks(deps) == ("promise_in_answer", "uncited_answer")


async def test_a_dropped_invented_acknowledgement_is_counted():
    deps = make_deps(C("policy_question"), answers=[f"I'm sorry your refund hasn't arrived yet. {ANSWER}"])
    assert await blocks(deps, "how long do refunds take?") == ("invented_ack",)


async def test_a_tone_review_block_is_counted():
    deps = deps_with(ScriptedChecker(RUDE, Verdict(ok=True)), UPSET)
    assert await blocks(deps, "this is useless") == ("tone_review",)


def test_counts_per_gate_on_status():
    rows = [row(gate_blocks=("promise_in_answer",)), row(gate_blocks=("promise_in_answer", "tone_review")), row()]
    assert gate_counts(rows) == {"promise_in_answer": 2, "tone_review": 1}
    from app.agent.metrics import build_report
    report = build_report(rows, None, NOW)
    assert report.last_24h.gate_blocks == {"promise_in_answer": 2, "tone_review": 1}
    assert report.recent[0].gate_blocks in (["promise_in_answer"], ["promise_in_answer", "tone_review"], [])


def test_the_live_sweep_summary_counts_blocks():
    from app.config import Settings
    results = [{"passed": True, "turn_seconds": [1], "respond": [], "classify_models": [], "errors": [],
                "cost_usd": 0, "gate_blocks": blocks_} for blocks_ in (["uncited_answer"], ["uncited_answer",
                                                                                        "invented_ack"])]
    assert live_summary(results, Settings(_env_file=None))["gate_blocks"] == {"uncited_answer": 2, "invented_ack": 1}


def test_the_simulation_summary_counts_blocks():
    assert sim_summary([], gate_blocks=["tone_review", "tone_review"])["gate_blocks"] == {"tone_review": 2}
    assert sim_summary([])["gate_blocks"] == {}
