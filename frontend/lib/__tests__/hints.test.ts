import { describe, expect, it } from "vitest";
import { applyEvent, applyHistory, initialConversation, startTurn, type Conversation } from "../conversation";

const escalation = { event: "escalation", data: { reason: "refund_request", ticket_id: "tk_1", priority: "normal" } } as const;
const done = { event: "done", data: { session_id: "session-0001" } } as const;
const token = { event: "token", data: { text: "Hello" } } as const;

function turn(state: Conversation, escalate = false): Conversation {
  const started = applyEvent(startTurn(state, "hi"), token);
  return applyEvent(escalate ? applyEvent(started, escalation) : started, done);
}

const hints = (state: Conversation) => state.messages.flatMap((m) => m.hints);

describe("one-time hints to the team view and trace", () => {
  it("points to the trace after the first finished turn only", () => {
    const first = turn(initialConversation());
    expect(first.messages.at(-1)?.hints).toEqual(["trace"]);
    expect(hints(turn(first))).toEqual(["trace"]);
  });

  it("points to the team view after the first ticket only", () => {
    const first = turn(turn(initialConversation()), true);
    expect(first.messages.at(-1)?.hints).toEqual(["team"]);
    expect(hints(turn(first, true))).toEqual(["trace", "team"]);
  });

  it("shows none after a reload", () => {
    const restored = applyHistory(initialConversation(), {
      mode: "bot", human_agent: null,
      entries: [{ seq: 1, role: "assistant", text: "Hi", author: null, at: "2026-01-01T00:00:00Z" }],
    });
    expect(hints(turn(restored, true))).toEqual([]);
  });

  it("does not point to the trace under a reply the AI never sent", () => {
    const silent = applyEvent(startTurn(initialConversation(), "hi"), done);
    expect(hints(silent)).toEqual([]);
    expect(hints(turn(silent))).toEqual(["trace"]);
  });
});
