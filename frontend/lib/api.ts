import type { HistoryEntry, SessionHistory, SessionUpdate } from "./conversation";
import type { AgentEvent } from "./events";
import { getWorkspaceId } from "./session";
import { SseParser } from "./sse";
import type { StatusReport } from "./status";

export const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000";

/** Rate limits and server errors are worth retrying; a 4xx validation error is not. */
function isRetryableStatus(status: number): boolean {
  return status === 429 || status >= 500;
}

export class ChatRequestError extends Error {
  constructor(message: string, readonly retryable: boolean) {
    super(message);
  }
}

/** Streams one agent turn. Yields events as they arrive; throws ChatRequestError if the request fails. */
export async function* streamChat(sessionId: string, message: string, signal?: AbortSignal): AsyncGenerator<AgentEvent> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/chat`, {
      method: "POST",
      headers: { "content-type": "application/json", accept: "text/event-stream" },
      body: JSON.stringify({ session_id: sessionId, message, workspace_id: getWorkspaceId() }),
      signal,
    });
  } catch {
    throw new ChatRequestError("Could not reach the support service. Check your connection and try again.", true);
  }
  if (!response.ok) throw await errorFrom(response, `The support service returned ${response.status}.`);
  if (!response.body) throw new ChatRequestError("The support service sent an empty reply.", true);
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  const parser = new SseParser();
  while (true) {
    const { value, done } = await reader.read();
    if (done) return;
    yield* parser.push(value);
  }
}

export interface VoiceToken {
  token: string;
  model: string;
  expiresAt: string;
}

/** Uses the server's `detail.message` (rate limits, voice errors) when there is one. */
async function errorFrom(response: Response, fallback: string): Promise<ChatRequestError> {
  const fallbackRetryable = isRetryableStatus(response.status);
  try {
    const body = (await response.json()) as { detail?: { message?: unknown; retryable?: unknown } };
    const { message, retryable } = body.detail ?? {};
    if (typeof message === "string") {
      return new ChatRequestError(message, typeof retryable === "boolean" ? retryable : fallbackRetryable);
    }
  } catch {
    // Not JSON: fall through to the generic message.
  }
  return new ChatRequestError(fallback, fallbackRetryable);
}

/** Asks the backend for a single-use Live token. The real API key never reaches the browser. */
export async function fetchVoiceToken(sessionId: string, signal?: AbortSignal): Promise<VoiceToken> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/voice/token`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ session_id: sessionId }),
      signal,
    });
  } catch {
    throw new ChatRequestError("Could not reach the support service. Check your connection and try again.", true);
  }
  if (!response.ok) throw await errorFrom(response, `Voice couldn't start (error ${response.status}).`);
  const body = (await response.json()) as { token?: unknown; model?: unknown; expires_at?: unknown };
  if (typeof body.token !== "string" || typeof body.model !== "string") {
    throw new ChatRequestError("Voice couldn't start. Please try again.", true);
  }
  return { token: body.token, model: body.model, expiresAt: String(body.expires_at ?? "") };
}

/** Human messages and decisions since `after`, for the widget's poll while a person is involved (log D41). */
export async function fetchUpdates(sessionId: string, after: number, signal?: AbortSignal): Promise<SessionUpdate> {
  // The server ignores workspace_id on this route; it is left over from the removed desk persistence.
  const query = `after=${after}&workspace_id=${encodeURIComponent(getWorkspaceId())}`;
  const response = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(sessionId)}/updates?${query}`, { signal });
  if (!response.ok) throw await errorFrom(response, `Updates failed (error ${response.status}).`);
  const body = (await response.json()) as Partial<SessionUpdate>;
  return { mode: body.mode ?? "bot", human_agent: body.human_agent ?? null, entries: Array.isArray(body.entries) ? body.entries : [] };
}

const HISTORY_ROLES: ReadonlySet<string> = new Set(["customer", "assistant", "human_agent", "system"]);

/** The chat so far, so a reloaded widget can show it again (log D96). */
export async function fetchHistory(sessionId: string, signal?: AbortSignal): Promise<SessionHistory> {
  const response = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(sessionId)}/history`, { signal });
  if (!response.ok) throw await errorFrom(response, `History failed (error ${response.status}).`);
  const body = (await response.json()) as Partial<SessionHistory>;
  const entries = Array.isArray(body.entries) ? body.entries.filter((e: HistoryEntry) => HISTORY_ROLES.has(e.role)) : [];
  return { mode: body.mode ?? "bot", human_agent: body.human_agent ?? null, entries };
}

export interface HelpSection { heading: string; slug: string; text: string; tiers: string[] }
export interface HelpArticle { doc: string; title: string; sections: HelpSection[] }
export interface HelpIndexEntry { doc: string; title: string; sections: string[] }

/** The help center is the policy docs the AI cites, served by the backend (log D45). */
export async function fetchHelp<T extends HelpArticle | { articles: HelpIndexEntry[] }>(doc?: string): Promise<T> {
  const response = await fetch(`${API_BASE}/api/help${doc ? `/${encodeURIComponent(doc)}` : ""}`);
  if (!response.ok) throw await errorFrom(response, response.status === 404 ? "There is no such help article." : "The help center is unavailable.");
  return (await response.json()) as T;
}

/** The public status report: totals and recent turn timings, never who was in a conversation (log D63). */
export async function fetchStatus(signal?: AbortSignal): Promise<StatusReport> {
  const response = await fetch(`${API_BASE}/api/status`, { signal });
  if (!response.ok) throw await errorFrom(response, "Status is unavailable right now.");
  return (await response.json()) as StatusReport;
}

/** "Did this solve it?" (log D68). The latest answer for a conversation replaces the earlier one. */
export async function sendFeedback(sessionId: string, resolved: boolean): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/sessions/${encodeURIComponent(sessionId)}/feedback`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ resolved, workspace_id: getWorkspaceId() }),
    });
  } catch {
    throw new ChatRequestError("Could not reach the support service. Check your connection and try again.", true);
  }
  if (!response.ok) throw await errorFrom(response, "We couldn't save that. Please try again.");
}
