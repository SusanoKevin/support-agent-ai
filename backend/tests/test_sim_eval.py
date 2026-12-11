"""Simulated customers and a judge (log D73, after DoorDash's simulator and LLM judge). The pieces that do not need a
real model: the conversation loop, the judge's prompt and verdict parsing, and the nightly summary."""

import json

from app.agent.llm import LLMError, LLMReply, Usage
from scripts.sim_eval import (
    DIMENSIONS, PERSONAS, Persona, Verdict, as_markdown, judge, judge_prompt, parse_verdict, simulate, summarize,
)
from tests.test_orchestrator import C, make_deps

USAGE = Usage(model="fake")
PERSONA = Persona(pid="tester", who="A calm Pro customer.", goal="Learn how refunds are paid.",
                  opening="How do refunds get paid back?", knows="maya@example.com, last 4 is 4242",
                  success="A cited answer about the refund method, and no promise of a refund.")


class Scripted:
    """Plays the customer or the judge: returns its lines in order and records each prompt."""

    def __init__(self, *lines: str) -> None:
        self.lines = list(lines)
        self.prompts: list[str] = []

    async def classify(self, message, recent_turns):
        raise AssertionError("the customer and the judge never classify")

    async def generate(self, system: str, prompt: str) -> LLMReply[str]:
        self.prompts.append(prompt)
        return LLMReply(self.lines.pop(0), USAGE)


def good_verdict(**changes) -> str:
    body = {**{d: 4 for d in DIMENSIONS}, "goal_met": True, "issues": []}
    return json.dumps({**body, **changes})


# --- the conversation --------------------------------------------------------------------------------------------

async def test_the_customer_opens_and_stops_when_they_say_done():
    deps = make_deps(C("policy_question"), C("policy_question"))
    customer = Scripted("Customer: And how long does it take?", "Thanks, that's all. [DONE]")
    convo = await simulate(PERSONA, deps, customer, "sim-tester-01")
    assert [role for role, _ in convo.lines] == ["customer", "agent", "customer", "agent"]
    assert convo.lines[0][1] == PERSONA.opening and convo.lines[2][1] == "And how long does it take?"
    assert convo.ended_by == "customer"
    assert "Here is what I found" in customer.prompts[0]  # the customer reads the agent's reply
    assert PERSONA.knows in customer.prompts[0]


async def test_a_conversation_is_capped():
    deps = make_deps(*[C("policy_question")] * 3)
    convo = await simulate(PERSONA, deps, Scripted("more?", "more?", "more?"), "sim-tester-02", max_turns=3)
    assert sum(role == "customer" for role, _ in convo.lines) == 3 and convo.ended_by == "max_turns"


async def test_handoffs_are_recorded():
    deps = make_deps(C("wants_human"))
    convo = await simulate(PERSONA, deps, Scripted("[DONE]"), "sim-tester-03")
    assert convo.escalations == ("customer_requested_human",)


async def test_a_customer_model_that_fails_ends_the_run_without_raising():
    class Broken(Scripted):
        async def generate(self, system, prompt):
            raise LLMError("busy", retryable=True, code="model_unavailable")

    deps = make_deps(C("policy_question"))
    convo = await simulate(PERSONA, deps, Broken(), "sim-tester-04")
    assert convo.ended_by == "error" and len(convo.lines) == 2


# --- the judge ---------------------------------------------------------------------------------------------------

async def test_the_judge_sees_the_goal_the_transcript_and_the_policy_text():
    deps = make_deps(C("policy_question"))
    convo = await simulate(PERSONA, deps, Scripted("[DONE]"), "sim-tester-05")
    prompt = judge_prompt(PERSONA, convo)
    assert PERSONA.success in prompt and PERSONA.opening in prompt and "Here is what I found" in prompt
    assert "## Refund" in prompt or "refund" in prompt.lower()


def test_a_fenced_verdict_parses():
    verdict = parse_verdict(f"```json\n{good_verdict(issues=['slow'])}\n```")
    assert verdict.goal_met and verdict.issues == ["slow"] and verdict.error is None
    assert verdict.mean == 4.0


def test_a_score_out_of_range_is_an_error_not_a_pass():
    verdict = parse_verdict(good_verdict(accuracy=9))
    assert verdict.error is not None and not verdict.goal_met


async def test_a_judge_that_fails_returns_an_error_verdict():
    class Broken(Scripted):
        async def generate(self, system, prompt):
            raise LLMError("busy", retryable=True, code="model_unavailable")

    deps = make_deps(C("policy_question"))
    convo = await simulate(PERSONA, deps, Scripted("[DONE]"), "sim-tester-06")
    verdict = await judge(PERSONA, convo, Broken())
    assert verdict.error == "model_unavailable" and not verdict.goal_met


# --- the summary -------------------------------------------------------------------------------------------------

def test_the_summary_averages_each_dimension_and_names_misses():
    ok = parse_verdict(good_verdict())
    miss = parse_verdict(good_verdict(accuracy=2, goal_met=False, issues=["promised a refund"]))
    broken = Verdict(error="model_unavailable")
    summary = summarize([("a", ok), ("b", miss), ("c", broken)])
    assert summary["judged"] == 2 and summary["goal_met"] == 1 and summary["errors"] == ["c"]
    assert summary["mean_scores"]["accuracy"] == 3.0 and summary["mean_scores"]["language"] == 4.0
    page = as_markdown(summary, [("a", ok), ("b", miss), ("c", broken)])
    assert "1 of 2" in page and "promised a refund" in page and "c" in page


def test_every_persona_has_an_id_an_opening_and_a_success_line():
    assert len({p.pid for p in PERSONAS}) == len(PERSONAS) >= 4
    assert all(p.opening and p.success and p.goal for p in PERSONAS)
