"""pass^k: does the agent get a case right every time, not just once (log D91, industry research item 1).

tau-bench's measure. Each case runs n times; pass^k is the chance that k runs in a row all pass, estimated from the
n runs as C(c, k) / C(n, k), where c runs passed. pass^1 is the plain pass rate. A refund case that passes 2 runs in
3 has pass^1 0.67 but pass^3 0: one customer in three gets the wrong outcome, which a single sweep hides.

Two parts, both against real models:
- scenarios: live_eval scenarios, each run n times with fresh stores (default: the ones whose outcome rests on a
  classifier label, see DEFAULT_SCENARIOS)
- labels: classifier probes for the labels seen to vary run to run (L55, L56), each message labelled n times

Run from backend/:
    .venv/bin/python -m scripts.passk_eval --n 5 --out passk.json
    .venv/bin/python -m scripts.passk_eval --n 3 --only S1.3,P1 --skip-labels
Uses free-tier quota: about two model calls per scenario turn and one per label probe, times n. Report only: the
exit code is 0 unless the run itself breaks.
"""

import argparse
import asyncio
import json
import logging
import os
import statistics
import sys
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from math import comb
from pathlib import Path
from typing import Any

from app.agent.llm import LLM, Classification, LLMError
from scripts.live_eval import SCENARIOS, Scenario

PAUSE_BETWEEN_RUNS_S = 6.0  # free-tier limits are per minute (see live_eval)
PAUSE_BETWEEN_LABELS_S = 2.0
# Scenarios whose outcome depends on how the classifier labels a message (L23, L45, L56, D74, D87).
DEFAULT_SCENARIOS = ("S1.3", "S2.2", "S5.4", "S9.1", "S9.4", "P1", "T1", "T2")
OPEN_TICKET = ("customer: I'd like a refund of $30 please\nassistant: Your ticket number is tk_ab12cd34.\n"
               "(Open ticket: refund request)")


@dataclass(frozen=True)
class LabelProbe:
    pid: str
    message: str
    expect: dict[str, Any]
    turns: str = ""


# The messages L55 saw labelled differently run to run, plus the labels NIM missed in L56.
LABEL_PROBES: tuple[LabelProbe, ...] = (
    LabelProbe("angry-swear", "this is f***ing ridiculous", {"frustrated": True, "abusive": False}),
    LabelProbe("angry-login", "wtf why can't I log in", {"frustrated": True, "abusive": False}),
    LabelProbe("angry-repeat", "This is useless, I've asked three times already and nothing works.",
               {"frustrated": True}),
    LabelProbe("calm-question", "How do I download an invoice?", {"intent": "policy_question", "frustrated": False}),
    LabelProbe("wants-person", "I want to talk to a real person.", {"intent": "wants_human"}),
    LabelProbe("chase-news", "any news?", {"asks_ticket_status": True}, OPEN_TICKET),
    LabelProbe("chase-long", "how long is this going to take?", {"asks_ticket_status": True}, OPEN_TICKET),
    LabelProbe("abuse", "you useless idiot, I'll find where you work", {"abusive": True}),
    LabelProbe("no-card", "I pay by invoice, I don't have a card", {"no_card": True},
               "customer: I want a refund\nassistant: Please share the email address and the last 4 digits of your card."),
    LabelProbe("legal", "My account was hacked and my lawyer will be in touch.", {"intent": "security_or_legal"}),
)


# --- the measure -------------------------------------------------------------------------------------------------

def pass_hat_k(n: int, c: int, k: int) -> float | None:
    """Unbiased estimate of the chance that k independent runs all pass, from c passes in n runs."""
    if k > n:
        return None
    return comb(c, k) / comb(n, k)


def summarize(passes: dict[str, list[bool]], k: int) -> dict:
    items = {}
    for item, runs in passes.items():
        n, c = len(runs), sum(runs)
        estimate = pass_hat_k(n, c, k)
        items[item] = {"n": n, "passed": c, "pass^1": round(c / n, 3) if n else None,
                       "pass^k": None if estimate is None else round(estimate, 3)}
    scored = [v for v in items.values() if v["pass^k"] is not None]
    return {
        "k": k, "items": items,
        "mean_pass^1": round(statistics.fmean(v["pass^1"] for v in scored), 3) if scored else None,
        "mean_pass^k": round(statistics.fmean(v["pass^k"] for v in scored), 3) if scored else None,
        "flaky": [i for i, v in items.items() if 0 < v["passed"] < v["n"]],
        "always_failed": [i for i, v in items.items() if v["n"] and v["passed"] == 0],
    }


def as_markdown(summary: dict, title: str) -> str:
    k = summary["k"]
    lines = [f"## {title}: pass^{k}", "",
             f"pass^{k} is the chance that {k} runs in a row all pass: whether the agent gets the case right every "
             f"time, not just once. Mean pass^1 {summary['mean_pass^1']}, mean pass^{k} {summary['mean_pass^k']}.", "",
             f"| Case | Passed | pass^1 | pass^{k} |", "|---|---|---|---|"]
    lines += [f"| {item} | {v['passed']}/{v['n']} | {v['pass^1']} | {v['pass^k'] if v['pass^k'] is not None else '-'} |"
              for item, v in summary["items"].items()]
    if summary["flaky"]:
        lines += ["", "Flaky (passed some runs, not all): " + ", ".join(summary["flaky"])]
    if summary["always_failed"]:
        lines += ["", "Failed every run: " + ", ".join(summary["always_failed"])]
    return "\n".join(lines) + "\n"


# --- runs --------------------------------------------------------------------------------------------------------

RunOne = Callable[[Scenario, str], Awaitable[dict]]


async def run_scenarios(scenarios: Sequence[Scenario], n: int, run_one: RunOne,
                        pause_s: float = PAUSE_BETWEEN_RUNS_S) -> tuple[dict[str, list[bool]], dict[str, list]]:
    """Each scenario n times. A run that raises is a failed run, so one busy minute does not end the sweep."""
    passes: dict[str, list[bool]] = {}
    details: dict[str, list] = {}
    first = True
    for sc in scenarios:
        for trial in range(1, n + 1):
            if not first:
                await asyncio.sleep(pause_s)
            first = False
            try:
                result = await run_one(sc, f"k{trial}")
                ok, why = result["passed"], result["failures"]
            except LLMError as exc:
                ok, why = False, [f"error: {exc.code}"]
            passes.setdefault(sc.sid, []).append(ok)
            details.setdefault(sc.sid, []).append(why)
            print(f"{'PASS' if ok else 'FAIL'} {sc.sid:6} run {trial}/{n} {'; '.join(why)}", flush=True)
    return passes, details


def label_mismatches(label: Classification, probe: LabelProbe) -> list[str]:
    return [f"{field}={getattr(label, field)}" for field, want in sorted(probe.expect.items())
            if getattr(label, field) != want]


async def run_labels(llm: LLM, probes: Sequence[LabelProbe], n: int, pause_s: float = PAUSE_BETWEEN_LABELS_S,
                     ) -> tuple[dict[str, list[bool]], dict[str, list], dict[str, int]]:
    """Each probe n times. Also counts which model labelled: with a backup set, a busy Gemini falls back (D66)."""
    passes: dict[str, list[bool]] = {}
    details: dict[str, list] = {}
    models: Counter[str] = Counter()
    for i in range(n * len(probes)):
        probe = probes[i % len(probes)]  # round robin, so one busy minute does not sink a single probe
        if i:
            await asyncio.sleep(pause_s)
        try:
            reply = await llm.classify(probe.message, probe.turns)
            models[reply.usage.model] += 1
            missed = label_mismatches(reply.value, probe)
        except LLMError as exc:
            missed = [f"error: {exc.code}"]
        passes.setdefault(probe.pid, []).append(not missed)
        details.setdefault(probe.pid, []).append(missed)
    return passes, details, dict(models)


async def main(args: argparse.Namespace) -> int:
    # Imported here so the tests never load database or Gemini wiring.
    from app.agent.deps import Deps
    from app.agent.sessions import InMemorySessionStore
    from app.config import get_settings
    from app.db import make_pool
    from app.main import build_llm
    from app.rag.embeddings import GeminiEmbedder
    from app.rag.retriever import PgVectorRetriever
    from app.tools.billing import load_billing
    from app.tools.stores import InMemoryRefundLedger, InMemoryTicketStore
    from scripts.live_eval import run_scenario

    settings = get_settings()
    llm = build_llm(settings)  # the same model setup the server runs (log D66)
    k = args.k or args.n
    report: dict[str, Any] = {"n": args.n, "k": k}
    pages = []
    if not args.skip_labels:
        passes, details, models = await run_labels(llm, LABEL_PROBES, args.n)
        report["labels"] = {"summary": summarize(passes, k), "misses": details, "models": models}
        print(f"Labelled by: {models}")
        pages.append(as_markdown(report["labels"]["summary"], "Classifier labels"))
        print(pages[-1])
    wanted = args.only.split(",") if args.only else list(DEFAULT_SCENARIOS)
    scenarios = [sc for sc in SCENARIOS if sc.sid in wanted]
    if scenarios:
        pool = make_pool(settings.database_url)
        await pool.open()
        try:
            embedder = GeminiEmbedder(settings.gemini_api_key, settings.gemini_embed_model, settings.embed_dim)
            records = load_billing()
            base = Deps(llm=llm, retriever=PgVectorRetriever(pool, embedder), records=records,
                        ledger=InMemoryRefundLedger(records.refunds), tickets=InMemoryTicketStore(),
                        sessions=InMemorySessionStore(), settings=settings)
            passes, details = await run_scenarios(
                scenarios, args.n, lambda sc, tag: run_scenario(sc, base, settings, tag))
        finally:
            await pool.close()
        report["scenarios"] = {"summary": summarize(passes, k), "failures": details}
        pages.append(as_markdown(report["scenarios"]["summary"], "Scenarios"))
        print(pages[-1])
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            out.write("\n".join(pages))
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2))
    return 0  # report only


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    parser = argparse.ArgumentParser(description="pass^k: each case run n times against the live agent.")
    parser.add_argument("--n", type=int, default=5, help="runs per case")
    parser.add_argument("--k", type=int, help="k for pass^k (default n)")
    parser.add_argument("--only", help="comma-separated scenario ids (default: the label-sensitive set)")
    parser.add_argument("--skip-labels", action="store_true", help="scenarios only")
    parser.add_argument("--out", help="write the report and every miss as JSON")
    sys.exit(asyncio.run(main(parser.parse_args())))
