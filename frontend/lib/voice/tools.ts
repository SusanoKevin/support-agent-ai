// Voice has one tool (backend/app/voice.py, log D29). Its answer comes from a normal chat turn on the same session.
import { stripCitations } from "../citations";
import type { ToolCall } from "./protocol";

export const ASK_TOOL = "ask_support_agent";
const MAX_MESSAGE = 2000; // ChatRequest.message max_length in backend/app/main.py
const NOTHING_HEARD = "I didn't catch the request. Ask the customer to say it again.";

/** Runs one chat turn and resolves with its reply text. Must not throw. */
export type AskAgent = (message: string) => Promise<string>;

/** Added for the voice model when the agent asks for identity (log D76): spoken details reach the Live model
 * unmasked, typed ones go through the chat turn and are masked. The backend decides when (`done.type_identity`). */
export const TYPE_IDENTITY_NOTE =
  "(Note for you, not to read out: ask the customer to type their email address and the last 4 digits of their card " +
  "in the chat box below, not to say them aloud.)";

export function voiceReply(reply: string, typeIdentity: boolean): string {
  return typeIdentity ? `${reply}\n\n${TYPE_IDENTITY_NOTE}` : reply;
}

export async function answerToolCall(call: ToolCall, ask: AskAgent): Promise<Record<string, unknown>> {
  if (call.name !== ASK_TOOL) return { error: `Unknown tool ${call.name}` };
  const message = typeof call.args.message === "string" ? call.args.message.trim().slice(0, MAX_MESSAGE) : "";
  if (!message) return { reply: NOTHING_HEARD };
  return { reply: stripCitations(await ask(message)) };
}
