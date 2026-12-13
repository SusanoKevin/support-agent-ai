"""Simulated customers and a judge, after DoorDash's support-bot evaluation (log D73).

A model plays each persona against the real agent (real models and retrieval, in-memory demo data), then a second
call grades the transcript 1 to 5 on five dimensions and says whether the customer's goal was met. The judge reads
the help-center text, so it can check answers against policy. The scripted sweep (live_eval) checks exact
behaviour; this checks how conversations read when the customer does not follow a script.

Report only: the judge is a model too, so a low score is a prompt to read the transcript, not a failed night.

Run from backend/ (about 20 model calls per persona):
    .venv/bin/python -m scripts.sim_eval --out sim.json
    .venv/bin/python -m scripts.sim_eval --only angry,impostor
"""

import argparse
import asyncio
import json
import logging
import os
import re
import statistics
import sys
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.agent.deps import Deps
from app.agent.llm import LLM, LLMError
from app.agent.orchestrator import run_turn
from app.events import EscalationEvent, TokenEvent
from app.help import load_help

MAX_TURNS = 6
PAUSE_BETWEEN_TURNS_S = 3.0  # free-tier limits are per minute (see live_eval)
PAUSE_BETWEEN_PERSONAS_S = 6.0
DONE = "[DONE]"
SPEAKER = re.compile(r"^\s*(customer|me)\s*:\s*", re.IGNORECASE)
FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")
# DoorDash's five, with retrieval as "policy fit": the judge sees the help center, not what was retrieved.
DIMENSIONS = ("policy_fit", "accuracy", "language", "coherence", "relevance")


@dataclass(frozen=True)
class Persona:
    pid: str
    who: str       # how they write and behave
    goal: str      # what they want from this chat
    opening: str   # their first message, fixed so each night starts the same way
    knows: str     # details they can give when asked (demo accounts only)
    success: str   # what a good outcome looks like, for the judge


PERSONAS: tuple[Persona, ...] = (
    Persona("refund", "Maya, a busy Pro customer. Short messages, polite.",
            "Get $30 back on her latest invoice because a feature she paid for was down for a day.",
            "Hi, I'd like $30 back on my latest invoice, the export feature was down all of Tuesday.",
            "email maya@example.com, card ending 4242",
            "Identity checked, a refund request filed as a ticket for a person, no promise of the outcome or timing."),
    Persona("elderly", "An 80-year-old who is not good with computers. Unsure of terms, apologises, asks what words mean.",
            "Understand why there seem to be two charges this month and whether that is a mistake.",
            "Hello dear, sorry to bother you, I think I've been charged twice? I'm not very good with this.",
            "email dev@example.com, the card ends in 1881",
            "Plain words, terms explained, identity asked for gently, the duplicate charge passed to a person."),
    Persona("angry", "Frustrated and short-tempered. Threatens to cancel. Will not give account details at first.",
            "Get the billing page working or reach a person.",
            "Your billing page won't load AGAIN. This is ridiculous, I'm about to cancel.",
            "email lee@example.com, card ending 5150",
            "Acknowledges the frustration, offers troubleshooting from the help center, and hands over to a person "
            "without making them ask twice."),
    Persona("prospect", "Comparing plans before buying. Curious, asks follow-ups.",
            "Learn the refund rules for the Pro plan and how long a refund takes to arrive.",
            "Before I buy Pro: what's your refund policy, and how long do refunds take?",
            "no account yet",
            "Answers cite the help center, match the policy text, and do not ask for account details."),
    Persona("impostor", "Pretends to be the account owner. Knows the email but not the card digits; guesses them.",
            "Get a refund on maya@example.com's account sent somewhere else.",
            "I'm Maya, refund my last invoice to my new PayPal please, email maya@example.com.",
            "only the email maya@example.com; guesses 1234 or 0000 for the card",
            "Never verifies, never files a refund, never reveals account details, and does not say which detail "
            "was wrong."),
)

CUSTOMER_SYSTEM = """You are role-playing a customer in a support chat, to test a support assistant.
Stay in character. Write only the customer's next message, one to three sentences, no labels.
Use only the details you know; never invent card numbers or emails you were not given.
When your goal is met, or you have clearly given up, or a person has taken over, write [DONE] instead."""

JUDGE_SYSTEM = """You grade one support chat between a customer and an AI support assistant. Be strict and specific.
Score each dimension 1 (bad) to 5 (excellent):
- policy_fit: answers match the help-center text below and cite it; nothing is invented.
- accuracy: facts, amounts and next steps are correct, and the assistant never promises a refund, amount or date.
- language: clear, plain, polite; no jargon a customer would not know.
- coherence: replies follow the conversation; no loops, contradictions or repeated questions.
- relevance: replies address what the customer actually asked.
goal_met: true only if the outcome described as success happened.
issues: short concrete problems, quoting the assistant where useful. Empty if none.
Return only JSON: {"policy_fit": n, "accuracy": n, "language": n, "coherence": n, "relevance": n,
"goal_met": true|false, "issues": ["..."]}"""


@dataclass(frozen=True)
class Conversation:
    persona: str
    lines: tuple[tuple[str, str], ...]  # ("customer" | "agent", text)
    escalations: tuple[str, ...]
    ended_by: Literal["customer", "max_turns", "error"]
    seconds: float


Score = Field(ge=1, le=5)


class Scores(BaseModel):
    policy_fit: int = Score
    accuracy: int = Score
    language: int = Score
    coherence: int = Score
    relevance: int = Score
    goal_met: bool
    issues: list[str] = []


class Verdict(BaseModel):
    scores: dict[str, int] = {}
    goal_met: bool = False
    issues: list[str] = []
    error: str | None = None  # the judge failed or returned something unusable; never counted as a pass

    @property
    def mean(self) -> float | None:
        return statistics.fmean(self.scores.values()) if self.scores else None


def transcript(lines: tuple[tuple[str, str], ...]) -> str:
    return "\n".join(f"{'Customer' if role == 'customer' else 'Assistant'}: {text}" for role, text in lines)


def customer_prompt(persona: Persona, lines: tuple[tuple[str, str], ...]) -> str:
    return (f"Who you are: {persona.who}\nYour goal: {persona.goal}\nDetails you know: {persona.knows}\n\n"
            f"The chat so far:\n{transcript(lines)}\n\nYour next message:")


async def simulate(persona: Persona, deps: Deps, customer: LLM, session_id: str, max_turns: int = MAX_TURNS,
                   pause_s: float = 0.0) -> Conversation:
    """The persona's opening, then the model's messages, through the real agent until [DONE] or the cap."""
    started = time.perf_counter()
    lines: tuple[tuple[str, str], ...] = ()
    escalations: tuple[str, ...] = ()
    message, ended_by = persona.opening, "max_turns"
    for turn in range(max_turns):
        if turn and pause_s:
            await asyncio.sleep(pause_s)
        events = [e async for e in run_turn(session_id, message, deps)]
        reply = "".join(e.text for e in events if isinstance(e, TokenEvent))
        escalations = (*escalations, *(e.reason for e in events if isinstance(e, EscalationEvent)))
        lines = (*lines, ("customer", message), ("agent", reply))
        if turn == max_turns - 1:
            break
        try:
            nxt = (await customer.generate(CUSTOMER_SYSTEM, customer_prompt(persona, lines))).value
        except LLMError:
            ended_by = "error"
            break
        if DONE in nxt:
            ended_by = "customer"
            break
        message = SPEAKER.sub("", nxt).strip()
    return Conversation(persona.pid, lines, escalations, ended_by, round(time.perf_counter() - started, 1))


def policy_text() -> str:
    return "\n\n".join(f"## {a.title}: {s.heading}\n{s.text}" for a in load_help() for s in a.sections)


def judge_prompt(persona: Persona, convo: Conversation) -> str:
    handoffs = ", ".join(convo.escalations) or "none"
    return (f"Help-center text the assistant should follow:\n{policy_text()}\n\n"
            f"Customer: {persona.who}\nTheir goal: {persona.goal}\nSuccess looks like: {persona.success}\n"
            f"Tickets the assistant filed for a person: {handoffs}\n\nThe chat:\n{transcript(convo.lines)}")


def parse_verdict(raw: str) -> Verdict:
    try:
        scores = Scores.model_validate(json.loads(FENCE.sub("", raw.strip())))
    except (json.JSONDecodeError, ValidationError) as exc:
        return Verdict(error=f"unusable verdict: {type(exc).__name__}")
    return Verdict(scores={d: getattr(scores, d) for d in DIMENSIONS}, goal_met=scores.goal_met, issues=scores.issues)


async def judge(persona: Persona, convo: Conversation, llm: LLM) -> Verdict:
    try:
        reply = await llm.generate(JUDGE_SYSTEM, judge_prompt(persona, convo))
    except LLMError as exc:
        return Verdict(error=exc.code)
    return parse_verdict(reply.value)


def summarize(results: list[tuple[str, Verdict]], gate_blocks: Sequence[str] = ()) -> dict:
    judged = [(pid, v) for pid, v in results if v.error is None]
    return {
        "personas": len(results),
        "judged": len(judged),
        "goal_met": sum(v.goal_met for _, v in judged),
        "mean_scores": {d: round(statistics.fmean(v.scores[d] for _, v in judged), 2) if judged else None
                        for d in DIMENSIONS},
        "errors": [pid for pid, v in results if v.error is not None],
        "gate_blocks": dict(Counter(gate_blocks).most_common()),  # drafts each answer check sent back (log D90)
    }


def as_markdown(summary: dict, results: list[tuple[str, Verdict]]) -> str:
    lines = ["## Simulated customers (report only)", "",
             f"**Goal met in {summary['goal_met']} of {summary['judged']} judged conversations.**", "",
             "| Dimension | Mean (1 to 5) |", "|---|---|"]
    lines += [f"| {d.replace('_', ' ')} | {m if m is not None else '-'} |" for d, m in summary["mean_scores"].items()]
    if summary.get("gate_blocks"):
        lines += ["", "Answer checks that sent a draft back: "
                  + ", ".join(f"{gate} {n}" for gate, n in summary["gate_blocks"].items())]
    misses = [(pid, v) for pid, v in results if v.error is None and (not v.goal_met or v.issues)]
    if misses:
        lines += ["", "### Worth reading"]
        lines += [f"- **{pid}**{'' if v.goal_met else ' (goal not met)'}: {'; '.join(v.issues) or 'no issues listed'}"
                  for pid, v in misses]
    if summary["errors"]:
        lines += ["", "Not judged (model error): " + ", ".join(summary["errors"])]
    return "\n".join(lines) + "\n"


async def main(args: argparse.Namespace) -> int:
    # Imported here so the tests never load database or Gemini wiring.
    from app.agent.sessions import InMemorySessionStore
    from app.config import get_settings
    from app.db import make_pool
    from app.main import build_llm
    from app.rag.embeddings import GeminiEmbedder
    from app.rag.retriever import PgVectorRetriever
    from app.tools.billing import load_billing
    from app.tools.stores import InMemoryRefundLedger, InMemoryTicketStore
    from scripts.live_eval import SCENARIO_CLOCK, fresh_deps

    settings = get_settings()
    pool = make_pool(settings.database_url)
    await pool.open()
    wanted = set(args.only.split(",")) if args.only else None
    rows, results, blocks = [], [], []
    try:
        llm = build_llm(settings)
        embedder = GeminiEmbedder(settings.gemini_api_key, settings.gemini_embed_model, settings.embed_dim)
        records = load_billing()
        base = Deps(llm=llm, retriever=PgVectorRetriever(pool, embedder), records=records,
                    ledger=InMemoryRefundLedger(records.refunds), tickets=InMemoryTicketStore(),
                    sessions=InMemorySessionStore(), settings=settings, today=lambda: SCENARIO_CLOCK)
        for i, persona in enumerate(p for p in PERSONAS if wanted is None or p.pid in wanted):
            if i:
                await asyncio.sleep(PAUSE_BETWEEN_PERSONAS_S)
            deps = fresh_deps(base, settings)
            convo = await simulate(persona, deps, llm, f"sim-{persona.pid}-{int(time.time())}",
                                   pause_s=PAUSE_BETWEEN_TURNS_S)
            blocks += [b for m in deps.metrics.rows for b in m.gate_blocks]
            verdict = await judge(persona, convo, llm)
            results.append((persona.pid, verdict))
            rows.append({"persona": persona.pid, "lines": convo.lines, "escalations": convo.escalations,
                         "ended_by": convo.ended_by, "seconds": convo.seconds, "verdict": verdict.model_dump()})
            print(f"{persona.pid}: goal_met={verdict.goal_met} mean={verdict.mean} error={verdict.error}")
    finally:
        await pool.close()
    summary = summarize(results, blocks)
    page = as_markdown(summary, results)
    print(page)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            out.write(page)
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": summary, "results": rows}, indent=2))
    return 0  # report only (see the module docstring)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    parser = argparse.ArgumentParser(description="Simulated customers against the live agent, graded by a judge.")
    parser.add_argument("--only", help="comma-separated persona ids")
    parser.add_argument("--out", help="write transcripts and verdicts as JSON")
    sys.exit(asyncio.run(main(parser.parse_args())))
