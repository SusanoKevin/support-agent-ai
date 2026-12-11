// The demo's support-team panel: the same /api/agent/* handoff routes a helpdesk would call, from the browser.
// The backend allows this only with HANDOFF_DEMO_OPEN, and only for this browser's own workspace.
import { API_BASE } from "./api";
import { getWorkspaceId } from "./session";

export type Decision = "approve" | "deny" | "resolve";

export interface RefundTriage {
  verdict: string;
  rule: string | null;
  amountUsd: number;
  limitUsd: number | null;
}

/** What the person reads before answering (log D69). Built by the backend from state, never model-written. */
export interface Briefing {
  problem: string;
  latest: string;
  whyNow: string;
  identity: string;
  checked: string[];
  told: string[];
  pushback: number;
  earlier: { id: string; summary: string; status: string }[];
  mood: string;
  conduct: string;
}

export interface TeamTicket {
  id: string;
  summary: string;
  team: string;
  priority: string;
  status: string;
  customer: string;
  sessionId: string | null;
  refund: RefundTriage | null;
  briefing: Briefing | null;
  /** The customer chased this ticket three times and no person has the chat (log D77). */
  customerWaiting: boolean;
  /** Who is working on it, set by the pick-up action (log D78). */
  pickedUpBy: string | null;
  resolution: { decision: string; reviewer: string; amountUsd: number | null } | null;
}

const AGENT_NAME = "Demo visitor";

type Json = Record<string, unknown>;
const isObject = (v: unknown): v is Json => typeof v === "object" && v !== null;
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const usd = (n: number) => `$${n.toFixed(2)}`;

function parseTriage(packet: unknown): RefundTriage | null {
  const triage = isObject(packet) ? packet.triage : null;
  if (!isObject(triage)) return null;
  const verdict = str(triage.verdict);
  const amountUsd = num(triage.amount_usd);
  if (verdict === null || amountUsd === null) return null;
  return { verdict, rule: str(triage.rule), amountUsd, limitUsd: num(triage.limit_usd) };
}

const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

function parseBriefing(packet: unknown): Briefing | null {
  const b = isObject(packet) ? packet.briefing : null;
  if (!isObject(b)) return null;
  const earlier = (Array.isArray(b.earlier_tickets) ? b.earlier_tickets : []).flatMap((t) => {
    const id = isObject(t) ? str(t.ticket_id) : null;
    return isObject(t) && id !== null ? [{ id, summary: str(t.summary) ?? "", status: str(t.status) ?? "" }] : [];
  });
  return {
    problem: str(b.problem) ?? "",
    latest: str(b.latest) ?? "",
    whyNow: str(b.why_now) ?? "",
    identity: str(b.identity) ?? "",
    checked: strings(b.checked),
    told: strings(b.customer_was_told),
    pushback: num(b.pushback) ?? 0,
    earlier,
    mood: [str(b.mood), str(b.mood_waiting)].filter(Boolean).join("; "),  // at filing, then while waiting (log D83)
    conduct: str(b.conduct) ?? "",
  };
}

function parseRow(row: unknown): TeamTicket | null {
  if (!isObject(row)) return null;
  const id = str(row.ticket_id);
  const status = str(row.status);
  if (id === null || status === null) return null;
  const customer = isObject(row.customer) ? str(row.customer.name) : null;
  const res = isObject(row.resolution) ? row.resolution : null;
  return {
    id,
    status,
    summary: str(row.summary) ?? "",
    team: str(row.team) ?? "general",
    priority: str(row.priority) ?? "normal",
    customer: customer ?? "Unverified customer",
    sessionId: str(row.session_id),
    refund: parseTriage(row.packet),
    briefing: parseBriefing(row.packet),
    customerWaiting: row.customer_waiting === true,
    pickedUpBy: str(row.picked_up_by),
    resolution: res && { decision: str(res.decision) ?? "", reviewer: str(res.reviewer) ?? "", amountUsd: num(res.amount_usd) },
  };
}

/** The ticket list from GET /api/agent/tickets. Rows that don't parse are dropped rather than breaking the panel. */
export function parseTickets(body: unknown): TeamTicket[] {
  const rows = isObject(body) && Array.isArray(body.tickets) ? body.tickets : [];
  return rows.map(parseRow).filter((t): t is TeamTicket => t !== null);
}

/** One line of the AI's triage note, for the person deciding. */
export function triageSummary(ticket: TeamTicket): string {
  const refund = ticket.refund;
  if (refund === null) return "";
  const asked = `${usd(refund.amountUsd)} requested.`;
  if (refund.verdict === "within_policy") return `${asked} Within policy.`;
  const rule = (refund.rule ?? "policy").replace(/_/g, " ");
  const limit = refund.limitUsd === null ? "" : ` (limit ${usd(refund.limitUsd)})`;
  return `${asked} Needs an exception: ${rule}${limit}.`;
}

/** What the customer reads in the chat; the visitor can edit it before sending. */
export function defaultNote(decision: Decision, amountUsd: number | null): string {
  if (decision === "approve") return `Approved. ${usd(amountUsd ?? 0)} is on its way back to your original payment method.`;
  if (decision === "deny") return "We reviewed your request and can't refund this charge under our policy. Reply here if you'd like to talk it through.";
  return "We've looked into this and it's sorted. Reply here if anything still looks wrong.";
}

async function call(path: string, body?: unknown): Promise<unknown> {
  const response = await fetch(`${API_BASE}/api/agent${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: { "content-type": "application/json", "x-workspace-id": getWorkspaceId(), "x-agent-name": AGENT_NAME },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new Error(response.status === 503 ? "The support-team view is off on this server." : `Request failed (${response.status}).`);
  return response.json();
}

export const fetchTickets = async () => parseTickets(await call("/tickets"));

export const decide = (ticketId: string, decision: Decision, note: string, amountUsd: number | null) =>
  call(`/tickets/${encodeURIComponent(ticketId)}/decision`, { decision, note, ...(decision === "approve" ? { amount_usd: amountUsd } : {}) });

export const pickUp = (ticketId: string) => call(`/tickets/${encodeURIComponent(ticketId)}/pick-up`, {});
export const takeOver = (sessionId: string) => call(`/conversations/${encodeURIComponent(sessionId)}/takeover`, { force: true });
export const sendAsTeam = (sessionId: string, text: string) => call(`/conversations/${encodeURIComponent(sessionId)}/messages`, { text });
export const handBack = (sessionId: string) => call(`/conversations/${encodeURIComponent(sessionId)}/release`, {});
