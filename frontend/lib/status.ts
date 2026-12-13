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
  /** Drafts each answer check sent back (log D90); missing from servers older than that. */
  gate_blocks?: Record<string, number>;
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
  gate_blocks?: string[];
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

export type Measure = Exclude<keyof WindowStats, "turns" | "conversations" | "rated" | "gate_blocks">;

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

// Keep in step with the reasons in backend/app/agent/guardrails.py and nodes._grounded_answer.
const GATE_LABELS: Record<string, string> = {
  uncited_answer: "Missing or wrong citation",
  promise_in_answer: "Promised an outcome",
  identity_ask_in_answer: "Asked for account details",
  unprofessional_answer: "Unprofessional wording",
  unsupported_detail: "Number or link not in the policy",
  invented_ack: "Opening line the customer never said, trimmed",
  tone_review: "Tone review for an upset customer",
};

/** Each answer check that fired, in plain words, most frequent first. */
export function gateLines(counts: Record<string, number> | undefined): { label: string; count: number }[] {
  return Object.entries(counts ?? {})
    .sort(([, a], [, b]) => b - a)
    .map(([id, count]) => ({ label: GATE_LABELS[id] ?? words(id), count }));
}

/** The models a turn called, each once: one model often both labels the message and writes the answer. */
export function modelsLabel(models: string[]): string {
  return models.length ? [...new Set(models)].join(", ") : "none (fixed reply)";
}
