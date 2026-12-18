// Pure state for one support conversation. Every function returns a new object; nothing is mutated.
import type { AgentEvent, Priority, StepState } from "./events";

export interface Step { step: string; label: string; state: StepState }
export interface ToolCall { name: string; input: Record<string, unknown>; output: Record<string, unknown> | null; ok: boolean }
export interface Escalation { reason: string; ticket_id: string | null; priority: Priority | null }
export interface TurnError { code: string; message: string; retryable: boolean }

export type Channel = "chat" | "voice";
/** bot: the AI answers. awaiting_human: a ticket is open. human: a person has taken over (log D41). */
export type Mode = "bot" | "awaiting_human" | "human";

/** A one-time pointer under a reply to a view a first-time visitor may miss (log D106). */
export type Hint = "team" | "trace";

export interface Message {
  id: string;
  /** human_agent and system messages come from the console through the updates poll, never from the AI. */
  role: "user" | "assistant" | "human_agent" | "system";
  author?: string | null;
  via: Channel;
  text: string;
  steps: Step[];
  tools: ToolCall[];
  escalation: Escalation | null;
  error: TurnError | null;
  hints: Hint[];
}

export interface TraceRow { step: string; latencyMs: number; model: string | null; tokensIn: number; tokensOut: number; costUsd: number }
export interface Turn { id: string; prompt: string; rows: TraceRow[] }

export interface Conversation {
  messages: Message[];
  turns: Turn[];
  busy: boolean;
  lastPrompt: string | null;
  mode: Mode;
  humanAgent: string | null;
  updatesCursor: number;
  /** No event yet several seconds after sending: probably the free server waking up (log D97). */
  slow: boolean;
  hintsShown: Hint[];
}

export interface UpdateEntry { seq: number; role: "human_agent" | "system"; text: string; author: string | null; at: string }
export interface SessionUpdate { mode: Mode; human_agent: string | null; entries: UpdateEntry[] }
export interface HistoryEntry { seq: number; role: "customer" | "assistant" | "human_agent" | "system"; text: string; author: string | null; at: string }
export interface SessionHistory { mode: Mode; human_agent: string | null; entries: HistoryEntry[] }

export interface Totals { latencyMs: number; tokensIn: number; tokensOut: number; costUsd: number }

export function initialConversation(): Conversation {
  return { messages: [], turns: [], busy: false, lastPrompt: null, mode: "bot", humanAgent: null, updatesCursor: 0, slow: false, hintsShown: [] };
}

function message(id: string, role: Message["role"], text: string, via: Channel): Message {
  return { id, role, via, text, steps: [], tools: [], escalation: null, error: null, hints: [] };
}

/** Voice turns run through the same agent, so they land in the same transcript and drawer (log D29). */
export function startTurn(state: Conversation, prompt: string, via: Channel = "chat"): Conversation {
  const n = state.turns.length + 1;
  return {
    ...state,
    messages: [...state.messages, message(`u${n}`, "user", prompt, via), message(`a${n}`, "assistant", "", via)],
    turns: [...state.turns, { id: `t${n}`, prompt, rows: [] }],
    busy: true,
    lastPrompt: prompt,
  };
}

function updateReply(state: Conversation, change: (m: Message) => Message): Conversation {
  const last = state.messages.length - 1;
  if (last < 0 || state.messages[last].role !== "assistant") return state;
  return { ...state, messages: state.messages.map((m, i) => (i === last ? change(m) : m)) };
}

function updateTurn(state: Conversation, row: TraceRow): Conversation {
  const last = state.turns.length - 1;
  if (last < 0) return state;
  return { ...state, turns: state.turns.map((t, i) => (i === last ? { ...t, rows: [...t.rows, row] } : t)) };
}

function upsertStep(steps: Step[], next: Step): Step[] {
  const index = steps.findIndex((s) => s.step === next.step && s.state === "started");
  return index === -1 ? [...steps, next] : steps.map((s, i) => (i === index ? next : s));
}

export function applyEvent(current: Conversation, event: AgentEvent): Conversation {
  const state = current.slow ? { ...current, slow: false } : current;
  switch (event.event) {
    case "status":
      return updateReply(state, (m) => ({ ...m, steps: upsertStep(m.steps, event.data) }));
    case "token":
      return updateReply(state, (m) => ({ ...m, text: m.text + event.data.text }));
    case "tool":
      return updateReply(state, (m) => ({ ...m, tools: [...m.tools, event.data] }));
    case "escalation":
      return { ...addHint(updateReply(state, (m) => ({ ...m, escalation: event.data })), "team"), mode: "awaiting_human" };
    case "error":
      return updateReply(state, (m) => ({ ...m, error: event.data }));
    case "trace": {
      const d = event.data;
      return updateTurn(state, {
        step: d.step, latencyMs: d.latency_ms, model: d.model, tokensIn: d.tokens_in, tokensOut: d.tokens_out, costUsd: d.cost_usd,
      });
    }
    case "done":
      return { ...addHint(dropSilentReply(state), "trace"), busy: false };
  }
}

/** Puts the hint under the AI's latest reply, once per session. */
function addHint(state: Conversation, hint: Hint): Conversation {
  if (state.hintsShown.includes(hint) || state.messages[state.messages.length - 1]?.role !== "assistant") return state;
  return { ...updateReply(state, (m) => ({ ...m, hints: [...m.hints, hint] })), hintsShown: [...state.hintsShown, hint] };
}

/** While a person has the chat the AI sends nothing, so its placeholder bubble goes (log D41). */
function dropSilentReply(state: Conversation): Conversation {
  const last = state.messages[state.messages.length - 1];
  const isSilent = last?.role === "assistant" && !last.text && last.steps.length === 0 && last.tools.length === 0
    && !last.error && !last.escalation;
  return isSilent ? { ...state, messages: state.messages.slice(0, -1) } : state;
}

/** Adds what the console sent since the last poll: human messages and decisions. */
export function applyUpdates(state: Conversation, update: SessionUpdate): Conversation {
  const fresh = update.entries.filter((e) => e.seq > state.updatesCursor);
  const added: Message[] = fresh.map((e) => ({ ...message(`h${e.seq}`, e.role, e.text, "chat"), author: e.author }));
  return {
    ...state,
    messages: [...state.messages, ...added],
    mode: update.mode,
    humanAgent: update.human_agent,
    updatesCursor: fresh.reduce((max, e) => Math.max(max, e.seq), state.updatesCursor),
  };
}

const HISTORY_ROLES: Record<HistoryEntry["role"], Message["role"]> = {
  customer: "user", assistant: "assistant", human_agent: "human_agent", system: "system",
};

/** Restores the chat after a reload. Only into an empty chat, so it never races a message already sent. */
export function applyHistory(state: Conversation, history: SessionHistory): Conversation {
  if (state.messages.length > 0 || history.entries.length === 0) return state;
  return {
    ...state,
    messages: history.entries.map((e) => ({ ...message(`r${e.seq}`, HISTORY_ROLES[e.role], e.text, "chat"), author: e.author })),
    mode: history.mode,
    humanAgent: history.human_agent,
    hintsShown: ["team", "trace"], // a returning visitor has seen the chat before
    updatesCursor: history.entries.reduce((max, e) => Math.max(max, e.seq), state.updatesCursor),
  };
}

/** Marks a turn that has heard nothing yet, so the widget can explain the wait. */
export function markSlow(state: Conversation): Conversation {
  const last = state.messages[state.messages.length - 1];
  const isWaiting = state.busy && last?.role === "assistant" && !last.text && last.steps.length === 0;
  return isWaiting ? { ...state, slow: true } : state;
}

/** Ends a turn the stream did not finish, for example when the network drops. */
export function failTurn(state: Conversation, error: TurnError): Conversation {
  return { ...updateReply(state, (m) => ({ ...m, error })), busy: false, slow: false };
}

export function totals(rows: TraceRow[]): Totals {
  return rows.reduce(
    (t, r) => ({ latencyMs: t.latencyMs + r.latencyMs, tokensIn: t.tokensIn + r.tokensIn, tokensOut: t.tokensOut + r.tokensOut, costUsd: t.costUsd + r.costUsd }),
    { latencyMs: 0, tokensIn: 0, tokensOut: 0, costUsd: 0 },
  );
}

export function sessionTotals(state: Conversation): Totals {
  return totals(state.turns.flatMap((t) => t.rows));
}
