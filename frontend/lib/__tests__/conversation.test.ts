import { describe, expect, it } from "vitest";
import { applyEvent, applyUpdates, initialConversation, sessionTotals, startTurn } from "../conversation";
import type { AgentEvent } from "../events";

function run(events: AgentEvent[], message = "Refund please") {
  return events.reduce(applyEvent, startTurn(initialConversation(), message));
}

const trace = (step: string, cost: number, tokensIn = 10, tokensOut = 5): AgentEvent => ({
  event: "trace",
  data: { step, latency_ms: 12.5, model: "gemini-3.8-flash", tokens_in: tokensIn, tokens_out: tokensOut, cost_usd: cost },
});

describe("conversation reducer", () => {
  it("adds the user message and an empty assistant message on send", () => {
    const state = startTurn(initialConversation(), "Hi");
    expect(state.messages.map((m) => m.role)).toEqual(["user", "assistant"]);
    expect(state.busy).toBe(true);
  });

  it("does not mutate the previous state", () => {
    const before = startTurn(initialConversation(), "Hi");
    const after = applyEvent(before, { event: "token", data: { text: "Hello" } });
    expect(before.messages[1].text).toBe("");
    expect(after.messages[1].text).toBe("Hello");
  });

  it("keeps a tool retry as its own row and shows the step as failed when the tool gave up", () => {
    const state = run([
      { event: "status", data: { step: "verify_account", state: "started", label: "Verifying Account Tier..." } },
      { event: "status", data: { step: "verify_account_retry", state: "failed", label: "Temporary problem, retrying..." } },
      { event: "status", data: { step: "verify_account", state: "failed", label: "Verifying Account Tier..." } },
    ]);
    expect(state.messages[1].steps.map((s) => [s.label, s.state])).toEqual([
      ["Verifying Account Tier...", "failed"],
      ["Temporary problem, retrying...", "failed"],
    ]);
  });

  it("tracks steps from started to completed or failed", () => {
    const state = run([
      { event: "status", data: { step: "classify_intent", state: "started", label: "Understanding..." } },
      { event: "status", data: { step: "classify_intent", state: "completed", label: "Understanding..." } },
      { event: "status", data: { step: "respond", state: "started", label: "Writing..." } },
      { event: "status", data: { step: "respond", state: "failed", label: "Writing..." } },
    ]);
    expect(state.messages[1].steps.map((s) => [s.step, s.state])).toEqual([
      ["classify_intent", "completed"],
      ["respond", "failed"],
    ]);
  });

  it("attaches tools, escalation and errors to the current assistant message", () => {
    const state = run([
      { event: "tool", data: { name: "verify_account", input: {}, output: { tier: "pro" }, ok: true } },
      { event: "escalation", data: { reason: "over_tier_limit", ticket_id: "T-1", priority: "normal" } },
      { event: "error", data: { code: "rate_limited", message: "Busy", retryable: true } },
    ]);
    const reply = state.messages[1];
    expect(reply.tools.map((t) => t.name)).toEqual(["verify_account"]);
    expect(reply.escalation?.ticket_id).toBe("T-1");
    expect(reply.error?.retryable).toBe(true);
  });

  it("groups trace rows by turn and totals them per session", () => {
    const first = run([trace("classify_intent", 0.0002), trace("respond", 0.003, 900, 120), { event: "done", data: { session_id: "s-1" } }]);
    const second = [trace("classify_intent", 0.0001)].reduce(applyEvent, startTurn(first, "Thanks"));
    expect(second.turns.map((t) => t.rows.length)).toEqual([2, 1]);
    expect(first.busy).toBe(false);
    const totals = sessionTotals(second);
    expect(totals.costUsd).toBeCloseTo(0.0033);
    expect(totals.tokensIn).toBe(920);
  });

  it("tags a turn that came from voice, so the shared transcript shows where it started", () => {
    const state = startTurn(startTurn(initialConversation(), "Hi"), "Refund my last charge", "voice");
    expect(state.messages.map((m) => m.via)).toEqual(["chat", "chat", "voice", "voice"]);
  });
});

describe("human agent updates (log D41)", () => {
  const update = (seq: number, role: "human_agent" | "system", text: string, author: string | null = null) => ({
    seq, role, text, author, at: "2026-11-19T10:00:00+00:00",
  });

  it("an escalation starts the wait for a person", () => {
    const state = run([{ event: "escalation", data: { reason: "refund_request", ticket_id: "tk_1", priority: "normal" } }]);
    expect(state.mode).toBe("awaiting_human");
  });

  it("adds human messages and decisions once, in order, and remembers the cursor", () => {
    const first = applyUpdates(initialConversation(), {
      mode: "human", human_agent: "Alex",
      entries: [update(3, "system", "Alex joined"), update(4, "human_agent", "Hi, I'm Alex", "Alex")],
    });
    expect(first.messages.map((m) => [m.role, m.text, m.author])).toEqual([
      ["system", "Alex joined", null], ["human_agent", "Hi, I'm Alex", "Alex"],
    ]);
    expect(first.updatesCursor).toBe(4);
    expect([first.mode, first.humanAgent]).toEqual(["human", "Alex"]);
    const again = applyUpdates(first, { mode: "human", human_agent: "Alex", entries: [update(4, "human_agent", "Hi, I'm Alex", "Alex")] });
    expect(again.messages).toHaveLength(2);
  });

  it("drops the empty reply bubble when a person has the chat and the AI stays silent", () => {
    const state = run([{ event: "done", data: { session_id: "s" } }], "thanks Alex");
    expect(state.messages.map((m) => m.role)).toEqual(["user"]);
    expect(state.busy).toBe(false);
  });

  it("keeps an empty reply that carries an error so Retry still shows", () => {
    const state = run([
      { event: "error", data: { code: "x", message: "Oops", retryable: true } },
      { event: "done", data: { session_id: "s" } },
    ]);
    expect(state.messages.map((m) => m.role)).toEqual(["user", "assistant"]);
  });
});
