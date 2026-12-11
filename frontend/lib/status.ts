/** The public status page (log D63): types for GET /api/status and the pure helpers the page renders with. */

export interface WindowStats {
  turns: number;
  p95_latency_ms: number | null;
  fallback_rate: number | null;
  redraft_rate: number | null;
  escalation_rate: number | null;
  error_rate: number | null;
  cost_per_conversation_usd: number | null;
  /** Customer outcome next to the safety numbers (log D68). */
  conversations: number;
  resolution_rate: number | null;
  rated: number;
  helpful_rate: number | null;
}

export interface DayStats { day: string; turns: number; p95_latency_ms: number | null; escalations: number }

export interface RecentTurn {
  at: string;
  latency_ms: number;
  models: string[];
  used_fallback: boolean;
  redrafts: number;
  escalation_reason: string | null;
  error_code: string | null;
}

export interface NightlyCheck {
  at: string;
  passed: number;
  total: number;
  failed: string[];
  reruns: number;
  median_answer_ms: number | null;
  cost_usd: number;
}

export interface StatusReport {
  generated_at: string;
  last_24h: WindowStats;
  last_7d: WindowStats;
  days: DayStats[];
  recent: RecentTurn[];
  nightly: NightlyCheck | null;
}

export type Measure = Exclude<keyof WindowStats, "turns" | "conversations" | "rated">;

/** Keep in step with THRESHOLDS in backend/scripts/check_metrics.py, which fails the nightly run. */
export const LIMITS: Partial<Record<Measure, number>> = {
  p95_latency_ms: 15_000,
  fallback_rate: 0.25,
  redraft_rate: 0.3,
  error_rate: 0.1,
};

const MIN_BAR_PX = 2;

export function formatRate(rate: number | null): string {
  if (rate === null) return "-";
  if (rate > 0 && rate < 0.005) return "<1%";
  return `${Math.round(rate * 100)}%`;
}

/** Bar lengths in pixels, scaled to the largest value; a non-zero value never vanishes. */
export function barHeights(values: (number | null)[], maxPx: number): number[] {
  const top = Math.max(0, ...values.map((v) => v ?? 0));
  if (top <= 0) return values.map(() => 0);
  return values.map((v) => (v ? Math.max(MIN_BAR_PX, Math.round((v / top) * maxPx)) : 0));
}

/** "2026-12-10" is a UTC calendar day from the server; show that day, not the browser's local shift of it. */
export function dayLabel(isoDay: string): string {
  const date = new Date(`${isoDay}T00:00:00Z`);
  const weekday = date.toLocaleDateString("en-US", { weekday: "short", timeZone: "UTC" });
  return `${weekday} ${date.getUTCDate()}`;
}

export function judge(measure: Measure, value: number | null): "ok" | "over" | "none" {
  const limit = LIMITS[measure];
  if (limit === undefined || value === null) return "none";
  return value > limit ? "over" : "ok";
}

export function nightlyHeadline(check: NightlyCheck | null): string {
  if (!check) return "No nightly check has run yet";
  const on = new Date(check.at).toLocaleDateString("en-US", { month: "long", day: "numeric", timeZone: "UTC" });
  return `${check.passed} of ${check.total} scenarios passed on ${on}`;
}

const words = (id: string): string => id.replace(/_/g, " ");
const TIMES = ["", "once", "twice"];

export function turnOutcome(turn: RecentTurn): { label: string; tone: "ok" | "bad" | "neutral" } {
  if (turn.error_code) return { label: `Error: ${words(turn.error_code)}`, tone: "bad" };
  if (turn.escalation_reason) return { label: `Passed to a person: ${words(turn.escalation_reason)}`, tone: "neutral" };
  const notes = [
    turn.redrafts ? `rewritten ${TIMES[turn.redrafts] ?? `${turn.redrafts} times`}` : "",
    turn.used_fallback ? "backup model" : "",
  ].filter(Boolean);
  return { label: notes.length ? `Answered (${notes.join(", ")})` : "Answered", tone: "ok" };
}

/** The models a turn called, each once: one model often both labels the message and writes the answer. */
export function modelsLabel(models: string[]): string {
  return models.length ? [...new Set(models)].join(", ") : "none (fixed reply)";
}
