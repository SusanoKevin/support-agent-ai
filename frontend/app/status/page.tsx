"use client";
import { useEffect, useState } from "react";
import { DayBars } from "@/components/status/DayBars";
import { fetchStatus } from "@/lib/api";
import { formatMs, formatUsd } from "@/lib/format";
import { formatRate, gateLines, judge, modelsLabel, nightlyHeadline, turnOutcome, type Measure, type StatusReport, type WindowStats } from "@/lib/status";

const REFRESH_MS = 60_000;

// Resolution sits next to the checks on purpose: a bot can look "resolved" by keeping people from the team or by
// answering without checks (Klarna, Intercom; log D68).
const TILES: { measure: Measure; label: string; show: (v: number | null) => string }[] = [
  { measure: "resolution_rate", label: "Solved without a person (and not rated no)", show: formatRate },
  { measure: "helpful_rate", label: "Customers who said it helped", show: formatRate },
  { measure: "p95_latency_ms", label: "Slowest 5% of replies", show: (v) => (v === null ? "-" : formatMs(v)) },
  { measure: "escalation_rate", label: "Passed to a person", show: formatRate },
  { measure: "redraft_rate", label: "Answers rewritten by the checks", show: formatRate },
  { measure: "fallback_rate", label: "Answered by a backup model", show: formatRate },
  { measure: "error_rate", label: "Turns that ended in an error", show: formatRate },
  { measure: "cost_per_conversation_usd", label: "Model cost per conversation", show: (v) => (v === null ? "-" : formatUsd(v)) },
];

function Window({ title, stats }: { title: string; stats: WindowStats }) {
  return (
    <section className="mt-8">
      <h2 className="text-sm font-semibold">{title} <span className="font-normal text-muted">· {stats.turns} turns, {stats.conversations} conversations, {stats.rated} rated</span></h2>
      <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3">
        {TILES.map(({ measure, label, show }) => {
          const value = stats[measure];
          const verdict = judge(measure, value);
          return (
            <div key={measure} className="rounded-2xl border border-line bg-surface p-4">
              <p className="text-xs text-muted">{label}</p>
              <p className="mt-1 text-2xl font-semibold tabular-nums">{show(value)}</p>
              {verdict !== "none" && (
                <p className={`mt-1 text-xs ${verdict === "over" ? "text-bad" : "text-ok"}`}>
                  {verdict === "over" ? "▲ Above the nightly limit" : "✓ Within the nightly limit"}
                </p>
              )}
            </div>
          );
        })}
      </div>
      <GateCounts counts={stats.gate_blocks} />
    </section>
  );
}

/** How often each answer check sent a draft back (log D90): a check that suddenly fires more is worth a look. */
function GateCounts({ counts }: { counts: Record<string, number> | undefined }) {
  const lines = gateLines(counts);
  return (
    <div className="mt-3 rounded-2xl border border-line bg-surface p-4">
      <p className="text-xs text-muted">Drafts the answer checks sent back</p>
      {lines.length === 0 ? (
        <p className="mt-1 text-sm">None</p>
      ) : (
        <ul className="mt-2 grid gap-1 text-sm sm:grid-cols-2">
          {lines.map(({ label, count }) => (
            <li key={label} className="flex justify-between gap-3">
              <span>{label}</span>
              <span className="font-semibold tabular-nums">{count}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function StatusPage() {
  const [report, setReport] = useState<StatusReport | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let controller = new AbortController();
    const load = () => {
      controller.abort();
      controller = new AbortController();
      fetchStatus(controller.signal)
        .then((r) => { setReport(r); setError(null); })
        .catch((e: unknown) => {
          if (e instanceof DOMException && e.name === "AbortError") return;
          setError(e instanceof Error ? e.message : "Status is unavailable right now.");
        });
    };
    load();
    const timer = setInterval(load, REFRESH_MS);
    return () => { clearInterval(timer); controller.abort(); };
  }, []);

  const nightly = report?.nightly ?? null;
  return (
    <>
      <h1 className="text-2xl font-semibold tracking-tight">Status</h1>
      <p className="mt-1 text-sm text-muted">
        How the support agent is doing, from every conversation. No message text or customer details are kept: only
        timings, which model answered, whether the safety checks rewrote an answer, handoffs, errors, cost, and
        the customer&apos;s yes or no to &ldquo;Did this solve it?&rdquo;.
      </p>
      {error && <p role="alert" className="mt-6 text-sm text-bad">{error}</p>}
      {!report && !error && <p className="mt-6 text-sm text-muted">Loading status...</p>}
      {report && (
        <>
          <section className="mt-6 rounded-2xl border border-line bg-surface p-5">
            <h2 className="text-sm font-semibold">Nightly live check</h2>
            <p className="mt-1 text-lg">{nightlyHeadline(nightly)}</p>
            {nightly && (
              <p className="mt-1 text-xs text-muted">
                {nightly.total} scripted conversations against the real models and database, every night.
                {nightly.reruns > 0 && ` ${nightly.reruns} rerun once after a first failure.`}
                {nightly.failed.length > 0 && ` Still failing: ${nightly.failed.join(", ")}.`}
                {nightly.median_answer_ms !== null && ` Median answer ${formatMs(nightly.median_answer_ms)}.`}
              </p>
            )}
          </section>

          <Window title="Last 24 hours" stats={report.last_24h} />
          <Window title="Last 7 days" stats={report.last_7d} />

          <div className="mt-8 grid gap-3 sm:grid-cols-2">
            <DayBars title="Turns per day" days={report.days} value={(d) => d.turns} format={(v) => `${v} turns`} />
            <DayBars title="Slowest 5% of replies per day" days={report.days} value={(d) => d.p95_latency_ms} format={formatMs} />
          </div>
          <p className="mt-2 text-xs text-muted">Days are calendar days in UTC; times in the table below are your local time.</p>

          <section className="mt-8">
            <h2 className="text-sm font-semibold">Recent turns</h2>
            {report.recent.length === 0 ? (
              <p className="mt-2 text-sm text-muted">No conversations in the last 7 days. Try the assistant on the home page.</p>
            ) : (
              <div className="mt-3 overflow-x-auto rounded-2xl border border-line bg-surface">
                <table className="w-full text-left text-sm">
                  <thead className="text-xs text-muted">
                    <tr><th className="px-4 py-2 font-medium">When</th><th className="px-4 py-2 font-medium">Reply time</th>
                      <th className="px-4 py-2 font-medium">Outcome</th><th className="px-4 py-2 font-medium">Models</th></tr>
                  </thead>
                  <tbody>
                    {report.recent.map((t) => {
                      const outcome = turnOutcome(t);
                      const tone = outcome.tone === "bad" ? "text-bad" : outcome.tone === "ok" ? "text-ok" : "";
                      return (
                        <tr key={t.at} className="border-t border-line">
                          <td className="px-4 py-2 whitespace-nowrap text-muted">{new Date(t.at).toLocaleString()}</td>
                          <td className="px-4 py-2 tabular-nums">{formatMs(t.latency_ms)}</td>
                          <td className={`px-4 py-2 ${tone}`}>{outcome.label}</td>
                          <td className="px-4 py-2 text-xs text-muted">{modelsLabel(t.models)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>
          <p className="mt-6 text-xs text-muted">Updated {new Date(report.generated_at).toLocaleTimeString()}. Refreshes every minute.</p>
        </>
      )}
    </>
  );
}
