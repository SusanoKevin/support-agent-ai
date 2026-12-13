import { describe, expect, it } from "vitest";
import { barHeights, dayLabel, formatRate, gateLines, judge, modelsLabel, nightlyHeadline, turnOutcome, type DayStats, type RecentTurn } from "../status";

const day = (iso: string, turns: number, p95: number | null = null): DayStats => ({
  day: iso, turns, p95_latency_ms: p95, escalations: 0,
});

const turn = (fields: Partial<RecentTurn> = {}): RecentTurn => ({
  at: "2026-12-10T11:55:00Z", latency_ms: 1200, models: ["gemini-3.5-flash-lite"], used_fallback: false,
  redrafts: 0, escalation_reason: null, error_code: null, ...fields,
});

describe("formatRate", () => {
  it("shows a whole percentage, and a dash when there was no traffic", () => {
    expect(formatRate(0.25)).toBe("25%");
    expect(formatRate(1 / 3)).toBe("33%");
    expect(formatRate(0.004)).toBe("<1%");
    expect(formatRate(0)).toBe("0%");
    expect(formatRate(null)).toBe("-");
  });
});

describe("barHeights", () => {
  it("scales to the tallest bar and keeps quiet days at zero", () => {
    expect(barHeights([4, 0, 2], 100)).toEqual([100, 0, 50]);
  });
  it("gives a non-zero bar at least a visible sliver", () => {
    expect(barHeights([1000, 1], 100)[1]).toBe(2);
  });
  it("draws nothing when every day is empty", () => {
    expect(barHeights([0, 0], 100)).toEqual([0, 0]);
    expect(barHeights([null, null], 100)).toEqual([0, 0]);
  });
  it("uses the same days as the report", () => {
    expect(barHeights([day("2026-12-09", 3), day("2026-12-10", 6)].map((d) => d.turns), 60)).toEqual([30, 60]);
  });
});

describe("dayLabel", () => {
  it("reads a server date as that calendar day, whatever the browser's time zone", () => {
    expect(dayLabel("2026-12-10")).toBe("Thu 10");
    expect(dayLabel("2026-12-06")).toBe("Sun 6");
  });
});

describe("judge", () => {
  it("compares with the nightly limits in backend/scripts/check_metrics.py", () => {
    expect(judge("p95_latency_ms", 4000)).toBe("ok");
    expect(judge("p95_latency_ms", 16000)).toBe("over");
    expect(judge("error_rate", 0.2)).toBe("over");
  });
  it("does not judge a measure with no limit or no data", () => {
    expect(judge("escalation_rate", 0.9)).toBe("none");
    expect(judge("fallback_rate", null)).toBe("none");
  });
});

describe("nightlyHeadline", () => {
  it("says how many scenarios passed and when", () => {
    const check = { at: "2026-12-10T06:41:00Z", passed: 42, total: 43, failed: ["P5"], reruns: 3, median_answer_ms: 812, cost_usd: 0.02 };
    expect(nightlyHeadline(check)).toBe("42 of 43 scenarios passed on December 10");
  });
  it("says when no nightly check has run yet", () => {
    expect(nightlyHeadline(null)).toBe("No nightly check has run yet");
  });
});

describe("turnOutcome", () => {
  it("names an error first, then a handoff, then a plain answer", () => {
    expect(turnOutcome(turn({ error_code: "model_unavailable", escalation_reason: "wants_human" }))).toEqual({ label: "Error: model unavailable", tone: "bad" });
    expect(turnOutcome(turn({ escalation_reason: "refund_request" }))).toEqual({ label: "Passed to a person: refund request", tone: "neutral" });
    expect(turnOutcome(turn())).toEqual({ label: "Answered", tone: "ok" });
  });
  it("notes a rewritten answer and a backup model", () => {
    expect(turnOutcome(turn({ redrafts: 1, used_fallback: true })).label).toBe("Answered (rewritten once, backup model)");
  });
});

describe("modelsLabel", () => {
  it("names each model once, and says when no model was called", () => {
    expect(modelsLabel(["gemini-3.5-flash-lite", "gemini-3.5-flash-lite"])).toBe("gemini-3.5-flash-lite");
    expect(modelsLabel(["gemini-3.5-flash-lite", "gemini-3.8-flash"])).toBe("gemini-3.5-flash-lite, gemini-3.8-flash");
    expect(modelsLabel([])).toBe("none (fixed reply)");
  });
});

describe("gateLines (log D90)", () => {
  it("names each answer check in plain words, most frequent first, and keeps unknown ids readable", () => {
    expect(gateLines({ tone_review: 1, promise_in_answer: 3, new_gate: 2 })).toEqual([
      { label: "Promised an outcome", count: 3 },
      { label: "new gate", count: 2 },
      { label: "Tone review for an upset customer", count: 1 },
    ]);
  });

  it("is empty when no check fired, or when an older server sends no counts", () => {
    expect(gateLines({})).toEqual([]);
    expect(gateLines(undefined)).toEqual([]);
  });
});
