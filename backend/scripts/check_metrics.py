"""Judge the last 24 hours of live traffic (log D62). Exits 1 when a threshold is crossed, so the nightly
GitHub Actions run fails and GitHub emails the repository owner.

    .venv/bin/python -m scripts.check_metrics
"""

import asyncio
import json
import os
import sys

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from app.config import get_settings
from app.db import CONNECT_KWARGS

# Below this many turns a rate means little (one bad turn of five is 20%), so nothing is judged.
MIN_TURNS = 20
# Upper limits. Escalation rate has none: it depends on what visitors ask, not on the system's health.
THRESHOLDS = {
    "p95_latency_ms": 15_000,  # the slowest 5% of replies; the model timeout is 20 s
    "fallback_rate": 0.25,  # replies from a backup model
    "redraft_rate": 0.30,  # answers rewritten after failing the citation or promise check
    "error_rate": 0.10,  # turns that ended in "I'm having trouble responding"
}


def problems(summary: dict) -> list[str]:
    if (summary.get("turns") or 0) < MIN_TURNS:
        return []
    return [f"{name} is {summary[name]:.3g}, above the limit of {limit:g}"
            for name, limit in THRESHOLDS.items() if summary.get(name) is not None and summary[name] > limit]


def as_markdown(summary: dict, found: list[str]) -> str:
    """The run's summary page on GitHub (log D63)."""
    turns = summary.get("turns") or 0
    lines = ["## Live traffic, last 24 hours", "", "| Measure | Value | Limit |", "|---|---|---|",
             f"| Turns | {turns} | at least {MIN_TURNS} to judge |"]
    for name in ("p95_latency_ms", "fallback_rate", "redraft_rate", "escalation_rate", "error_rate",
                 "cost_per_conversation_usd"):
        value = summary.get(name)
        shown = "-" if value is None else f"{value:.3g}"
        lines.append(f"| {name} | {shown} | {THRESHOLDS.get(name, '-')} |")
    lines.append("")
    if turns < MIN_TURNS:
        lines.append(f"Not judged: only {turns} turns.")
    lines += [f"- {p}" for p in found] or (["All within limits."] if turns >= MIN_TURNS else [])
    return "\n".join(lines) + "\n"


async def main() -> int:
    async with await AsyncConnection.connect(get_settings().database_url, connect_timeout=10,
                                             row_factory=dict_row, **CONNECT_KWARGS) as conn:
        cursor = await conn.execute("select * from turn_metrics_24h")
        summary = await cursor.fetchone() or {}
    print(json.dumps(summary, indent=2, default=float))
    if (summary.get("turns") or 0) < MIN_TURNS:
        print(f"Only {summary.get('turns') or 0} turns in 24 hours; need {MIN_TURNS} to judge.")
    found = problems(summary)
    for problem in found:
        print(f"::error::{problem}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as page:
            page.write(as_markdown(summary, found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
