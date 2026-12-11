import { describe, expect, it } from "vitest";
import { defaultNote, parseTickets, triageSummary, type TeamTicket } from "../team";

const row = {
  ticket_id: "tk_1",
  summary: "Refund above the tier limit",
  reason: "over_tier_limit",
  priority: "normal",
  team: "billing",
  status: "open",
  session_id: "s-1",
  customer: { name: "Maya Chen", email: "maya@example.com", tier: "pro" },
  packet: {
    triage: { verdict: "needs_exception", rule: "over_tier_limit", amount_usd: 80, limit_usd: 50, refundable_remaining_usd: 87 },
  },
  resolution: null,
};

describe("parseTickets", () => {
  it("keeps the fields the panel shows and reads the refund triage", () => {
    const [t] = parseTickets({ tickets: [row] });
    expect(t).toMatchObject({ id: "tk_1", team: "billing", status: "open", customer: "Maya Chen", sessionId: "s-1" });
    expect(t.refund).toEqual({ verdict: "needs_exception", rule: "over_tier_limit", amountUsd: 80, limitUsd: 50 });
  });

  it("treats a ticket without triage as a non-refund ticket", () => {
    const [t] = parseTickets({ tickets: [{ ...row, packet: {}, customer: null }] });
    expect(t.refund).toBeNull();
    expect(t.customer).toBe("Unverified customer");
  });

  it("reads the customer-waiting flag, false when absent (log D77)", () => {
    expect(parseTickets({ tickets: [{ ...row, customer_waiting: true }] })[0].customerWaiting).toBe(true);
    expect(parseTickets({ tickets: [row] })[0].customerWaiting).toBe(false);
  });

  it("reads who picked the ticket up, null when nobody has (log D78)", () => {
    expect(parseTickets({ tickets: [{ ...row, picked_up_by: "Kim" }] })[0].pickedUpBy).toBe("Kim");
    expect(parseTickets({ tickets: [row] })[0].pickedUpBy).toBeNull();
  });

  it("drops malformed rows instead of throwing", () => {
    expect(parseTickets({ tickets: [{ nope: 1 }, row] })).toHaveLength(1);
    expect(parseTickets(null)).toEqual([]);
  });

  it("reads the handoff briefing, keeping only text lines (log D69)", () => {
    const briefing = {
      problem: "My invoice shows the wrong company name", latest: "get me a person", why_now: "Customer asked for a person",
      identity: "Not verified", checked: ["Searched the help articles", 7], customer_was_told: ["Here is what I found"],
      customer_messages: 2, pushback: 1, earlier_tickets: [{ ticket_id: "tk_0", summary: "Earlier", status: "resolved" }, "junk"],
    };
    const [t] = parseTickets({ tickets: [{ ...row, packet: { ...row.packet, briefing } }] });
    expect(t.briefing).toEqual({
      problem: "My invoice shows the wrong company name", latest: "get me a person", whyNow: "Customer asked for a person",
      identity: "Not verified", checked: ["Searched the help articles"], told: ["Here is what I found"], pushback: 1,
      earlier: [{ id: "tk_0", summary: "Earlier", status: "resolved" }], mood: "", conduct: "",
    });
  });

  it("reads the mood and conduct lines so the person knows how the chat went (log D70, D82)", () => {
    const briefing = { problem: "x", mood: "Frustrated in 2 messages", conduct: "Abusive in 2 messages" };
    const [t] = parseTickets({ tickets: [{ ...row, packet: { ...row.packet, briefing } }] });
    expect([t.briefing?.mood, t.briefing?.conduct]).toEqual(["Frustrated in 2 messages", "Abusive in 2 messages"]);
  });

  it("shows the mood at filing and while waiting together (log D83)", () => {
    const briefing = { mood: "Frustrated in 2 messages", mood_waiting: "Frustrated in 1 message while waiting" };
    const [t] = parseTickets({ tickets: [{ ...row, packet: { ...row.packet, briefing } }] });
    expect(t.briefing?.mood).toBe("Frustrated in 2 messages; Frustrated in 1 message while waiting");
  });

  it("has no briefing for a ticket filed before briefings existed", () => {
    expect(parseTickets({ tickets: [row] })[0].briefing).toBeNull();
  });

  it("reads the decision once a person has made one", () => {
    const [t] = parseTickets({ tickets: [{ ...row, status: "resolved", resolution: { decision: "approve", reviewer: "Kim", amount_usd: 30 } }] });
    expect(t.resolution).toEqual({ decision: "approve", reviewer: "Kim", amountUsd: 30 });
  });
});

describe("triageSummary", () => {
  const ticket = (refund: TeamTicket["refund"]): TeamTicket => ({ ...parseTickets({ tickets: [row] })[0], refund });

  it("says within policy plainly", () => {
    expect(triageSummary(ticket({ verdict: "within_policy", rule: null, amountUsd: 30, limitUsd: 50 }))).toBe("$30.00 requested. Within policy.");
  });

  it("names the rule and the limit when an exception is needed", () => {
    expect(triageSummary(ticket({ verdict: "needs_exception", rule: "over_tier_limit", amountUsd: 80, limitUsd: 50 })))
      .toBe("$80.00 requested. Needs an exception: over tier limit (limit $50.00).");
  });

  it("has nothing to say for a non-refund ticket", () => {
    expect(triageSummary(ticket(null))).toBe("");
  });
});

describe("defaultNote", () => {
  it("writes a customer-facing note for each decision", () => {
    expect(defaultNote("approve", 30)).toBe("Approved. $30.00 is on its way back to your original payment method.");
    expect(defaultNote("deny", 80)).toMatch(/^We reviewed your request/);
    expect(defaultNote("resolve", null)).toMatch(/^We've looked into this/);
  });
});
