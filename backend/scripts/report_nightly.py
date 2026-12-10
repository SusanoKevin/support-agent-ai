"""Save the nightly live sweep's result and write it on the run's GitHub page (log D63).

Merges the sweep with its single rerun of failed scenarios (a rerun that passes replaces the first failure),
writes one eval_runs row for /status, and appends a summary to $GITHUB_STEP_SUMMARY when it is set.

    .venv/bin/python -m scripts.report_nightly sweep.json [rerun.json]
"""

import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.agent.metrics import NightlyCheck, PgMetrics
from app.config import get_settings
from app.db import make_pool


def merge(sweep: dict, rerun: dict | None, at: datetime) -> NightlyCheck:
    results = {r["id"]: r for r in sweep["results"]}
    reran = rerun["results"] if rerun else []
    results.update({r["id"]: r for r in reran})
    return NightlyCheck(
        at=at, passed=sum(r["passed"] for r in results.values()), total=len(results),
        failed=[sid for sid, r in results.items() if not r["passed"]], reruns=len(reran),
        median_answer_ms=sweep["summary"].get("answer_ms_median_main_model"),
        cost_usd=round(sweep["summary"]["cost_usd"] + (rerun["summary"]["cost_usd"] if rerun else 0.0), 5),
    )


def summary_markdown(check: NightlyCheck) -> str:
    median = "-" if check.median_answer_ms is None else f"{check.median_answer_ms:.0f} ms"
    lines = ["## Nightly live sweep", "",
             f"**{check.passed} of {check.total} scenarios passed** "
             f"({check.reruns} rerun once after a first failure).", "",
             f"- Median answer time: {median}",
             f"- Cost: ${check.cost_usd:.4f}"]
    if check.failed:
        lines += ["", "Still failing after the rerun: " + ", ".join(check.failed)]
    return "\n".join(lines) + "\n"


async def save(check: NightlyCheck) -> None:
    pool = make_pool(get_settings().database_url)
    await pool.open()
    try:
        await PgMetrics(pool).record_check(check)
    finally:
        await pool.close()


def main(paths: list[str]) -> int:
    sweep = json.loads(Path(paths[0]).read_text())
    rerun_path = Path(paths[1]) if len(paths) > 1 else None
    rerun = json.loads(rerun_path.read_text()) if rerun_path and rerun_path.exists() else None
    check = merge(sweep, rerun, datetime.now(UTC))
    text = summary_markdown(check)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as page:
            page.write(text)
    asyncio.run(save(check))
    return 0 if not check.failed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
