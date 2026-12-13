"""pass^k (log D91): the same case run n times, scored on whether it passes every time. No test calls Gemini or the
database: scenario runs and the classifier are injected."""

import pytest

from app.agent.llm import LLMError, LLMReply, Usage
from scripts.passk_eval import (
    LABEL_PROBES, LabelProbe, as_markdown, label_mismatches, pass_hat_k, run_labels, run_scenarios, summarize,
)
from scripts.live_eval import SCENARIOS
from tests.test_orchestrator import C


# --- the estimate ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("n", "c", "k", "expected"), [
    (5, 5, 3, 1.0), (5, 4, 1, 0.8), (5, 4, 3, 0.4), (3, 2, 3, 0.0), (5, 0, 1, 0.0),
])
def test_pass_hat_k_is_the_chance_k_runs_in_a_row_all_pass(n, c, k, expected):
    assert pass_hat_k(n, c, k) == pytest.approx(expected)


def test_pass_hat_k_needs_at_least_k_runs():
    assert pass_hat_k(2, 2, 3) is None


def test_the_summary_names_flaky_cases_and_averages_both_measures():
    summary = summarize({"steady": [True] * 4, "flaky": [True, False, True, True], "broken": [False] * 4}, k=4)
    assert summary["items"]["flaky"] == {"n": 4, "passed": 3, "pass^1": 0.75, "pass^k": 0.0}
    assert summary["flaky"] == ["flaky"] and summary["always_failed"] == ["broken"]
    assert summary["mean_pass^1"] == pytest.approx((1 + 0.75 + 0) / 3, abs=1e-3)
    assert summary["mean_pass^k"] == pytest.approx(1 / 3, abs=1e-3)


def test_the_report_explains_the_measure_and_lists_the_flaky_cases():
    page = as_markdown(summarize({"S1.3": [True, False, True]}, k=3), title="Scenarios")
    assert "pass^3" in page and "S1.3" in page and "2/3" in page and "every time" in page


# --- scenarios ---------------------------------------------------------------------------------------------------

async def test_each_scenario_runs_n_times_with_its_own_tag():
    seen = []

    async def run_one(sc, tag):
        seen.append((sc.sid, tag))
        return {"id": sc.sid, "passed": tag != "k2", "failures": [] if tag != "k2" else ["x"]}

    passes, details = await run_scenarios(SCENARIOS[:2], n=3, run_one=run_one, pause_s=0)
    assert seen[:3] == [(SCENARIOS[0].sid, "k1"), (SCENARIOS[0].sid, "k2"), (SCENARIOS[0].sid, "k3")]
    assert passes[SCENARIOS[0].sid] == [True, False, True]
    assert details[SCENARIOS[0].sid][1] == ["x"]


async def test_a_scenario_run_that_raises_is_a_failed_run_not_a_crash():
    async def run_one(sc, tag):
        raise LLMError("busy", retryable=True, code="rate_limited")

    passes, details = await run_scenarios(SCENARIOS[:1], n=2, run_one=run_one, pause_s=0)
    assert passes[SCENARIOS[0].sid] == [False, False] and "rate_limited" in details[SCENARIOS[0].sid][0][0]


# --- classifier labels (L55) -------------------------------------------------------------------------------------

def test_a_label_matches_only_when_every_expected_field_does():
    probe = LabelProbe("angry", "ridiculous", expect={"frustrated": True, "intent": "policy_question"})
    assert label_mismatches(C("policy_question", frustrated=True), probe) == []
    assert label_mismatches(C("other", frustrated=False), probe) == ["frustrated=False", "intent=other"]


class Alternating:
    def __init__(self, labels) -> None:
        self.labels, self.calls = list(labels), []

    async def classify(self, message, recent_turns):
        self.calls.append((message, recent_turns))
        label = self.labels.pop(0)
        if isinstance(label, Exception):
            raise label
        return LLMReply(label, Usage(model="fake"))


async def test_each_probe_is_labelled_n_times_and_a_failed_call_counts_as_a_miss():
    probe = LabelProbe("angry", "this is ridiculous", expect={"frustrated": True}, turns="(Open ticket: x)")
    llm = Alternating([C("other", frustrated=True), C("other"), LLMError("busy", retryable=True, code="timeout")])
    passes, details, models = await run_labels(llm, (probe,), n=3, pause_s=0)
    assert passes["angry"] == [True, False, False]
    assert details["angry"] == [[], ["frustrated=False"], ["error: timeout"]]
    assert models == {"fake": 2}  # which provider labelled, since a busy Gemini falls back to NIM (D66)
    assert llm.calls[0] == ("this is ridiculous", "(Open ticket: x)")


def test_the_probes_cover_the_labels_that_varied():  # L55 frustration, L56 chasing and asking for a person
    fields = {f for p in LABEL_PROBES for f in p.expect}
    assert {"frustrated", "asks_ticket_status", "intent", "abusive"} <= fields
    assert len({p.pid for p in LABEL_PROBES}) == len(LABEL_PROBES)


def test_the_ticket_explanation_is_a_live_scenario():  # L54, so the sweep and pass^k cover it
    assert "T2" in {sc.sid for sc in SCENARIOS}
