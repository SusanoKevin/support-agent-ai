"use client";
import { Fragment, useEffect, useRef, useState, useSyncExternalStore, type KeyboardEvent, type ReactNode } from "react";
import { API_BASE, ChatRequestError, fetchHistory, fetchUpdates, streamChat } from "@/lib/api";
import { onAskAgent } from "@/lib/askAgent";
import { applyEvent, applyHistory, applyUpdates, failTurn, initialConversation, markSlow, sessionTotals, startTurn, type Channel, type Conversation, type Hint } from "@/lib/conversation";
import { getServerSessionId, getSessionId, resetSessionId, subscribeSessionId } from "@/lib/session";
import { voiceReply } from "@/lib/voice/tools";
import { Composer } from "./chat/Composer";
import { FeedbackBar } from "./chat/FeedbackBar";
import { MessageBubble } from "./chat/MessageBubble";
import { TraceDrawer } from "./observability/TraceDrawer";
import { TeamPanel } from "./team/TeamPanel";
import { useVoiceCall } from "./voice/useVoiceCall";
import { VoicePanel } from "./voice/VoicePanel";

type View = "chat" | "voice" | "trace" | "team";

const AGENT_BUSY = "The support agent is still working on the last request. Ask the customer to wait a moment.";
const AGENT_FAILED = "The support agent couldn't be reached just now. Ask the customer to try again in a moment.";
const PERSON_IN_CHAT = "A member of our support team has joined this chat. Please continue with them in text.";
// A person can join at any time, so the widget always checks, faster once a person is involved (log D41).
const POLL_ACTIVE_MS = 2000;
const POLL_IDLE_MS = 10000;
const SLOW_AFTER_MS = 5000; // no event by then: the free server is probably waking up (log D97)
const CONFIRM_RESET_MS = 3000; // "Start over?" waits this long for the second tap (log D97)
const RESET_NOTE = "Demo data resets when the server restarts or sleeps.";
const FOCUSABLE = 'button:not([disabled]), textarea:not([disabled]), input:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';
const CITATION_MARK = /\s*\[[a-z_]+:\d+:\d+\]/g;

// The panel covers the whole screen below the `sm` breakpoint, so it acts as a modal there (log D97).
const NARROW = "(max-width: 639px)";
function subscribeNarrow(notify: () => void): () => void {
  const query = window.matchMedia(NARROW);
  query.addEventListener("change", notify);
  return () => query.removeEventListener("change", notify);
}
const isNarrowNow = () => window.matchMedia(NARROW).matches;
const isNarrowOnServer = () => false;

const HINT_LABELS: Record<Hint, string> = { team: "See what the support team sees", trace: "See every step" };

const SUGGESTIONS = [
  "What is your refund policy for Pro plans?",
  "I want a $30 refund on invoice in_m1. maya@example.com, last 4 is 4242",
  "Where can I read about refund timing?",
  "Can I talk to a person?",
];

/** Floating support chat: a launcher bubble that opens a panel with chat, live voice and the trace. */
export function SupportWidget() {
  const [conversation, setConversation] = useState<Conversation>(initialConversation);
  const sessionId = useSyncExternalStore(subscribeSessionId, getSessionId, getServerSessionId);
  const [isOpen, setIsOpen] = useState(false);
  const [view, setView] = useState<View>("chat");
  const abortRef = useRef<AbortController | null>(null);
  const busyRef = useRef(false);
  const endRef = useRef<HTMLDivElement>(null);
  const call = useVoiceCall(sessionId, (message) => runTurn(message, "voice"));
  const isNarrow = useSyncExternalStore(subscribeNarrow, isNarrowNow, isNarrowOnServer);
  const [isConfirmingReset, setIsConfirmingReset] = useState(false);
  const launcherRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const wasOpenRef = useRef(false);

  useEffect(() => () => abortRef.current?.abort(), []);

  // Wake the free server while the visitor reads, so the first reply isn't the one that waits (log D97).
  useEffect(() => {
    fetch(`${API_BASE}/health`).catch(() => undefined);
  }, []);

  // Focus moves into the panel when it opens and back to the launcher when it closes (log D97).
  useEffect(() => {
    if (isOpen) requestAnimationFrame(() => document.getElementById("composer")?.focus());
    else if (wasOpenRef.current) launcherRef.current?.focus();
    wasOpenRef.current = isOpen;
  }, [isOpen]);

  useEffect(() => {
    if (!isConfirmingReset) return;
    const timer = setTimeout(() => setIsConfirmingReset(false), CONFIRM_RESET_MS);
    return () => clearTimeout(timer);
  }, [isConfirmingReset]);

  // After a reload the session id survives, so show the chat the agent still remembers (log D96).
  useEffect(() => {
    if (!sessionId) return;
    const controller = new AbortController();
    fetchHistory(sessionId, controller.signal)
      .then((history) => setConversation((c) => applyHistory(c, history)))
      .catch(() => undefined); // without history the chat simply starts empty, as before
    return () => controller.abort();
  }, [sessionId]);

  const cursorRef = useRef(0);
  useEffect(() => {
    cursorRef.current = conversation.updatesCursor;
  }, [conversation.updatesCursor]);
  const hasChat = conversation.messages.length > 0;
  const isPersonInvolved = conversation.mode !== "bot";
  useEffect(() => {
    if (!sessionId || !hasChat) return;
    const controller = new AbortController();
    const timer = setInterval(() => {
      fetchUpdates(sessionId, cursorRef.current, controller.signal)
        .then((update) => setConversation((c) => applyUpdates(c, update)))
        .catch(() => undefined); // a missed poll is retried on the next tick
    }, isPersonInvolved ? POLL_ACTIVE_MS : POLL_IDLE_MS);
    return () => {
      clearInterval(timer);
      controller.abort();
    };
  }, [sessionId, hasChat, isPersonInvolved]);

  const isHumanMode = conversation.mode === "human";
  const stopCall = call.stop;
  useEffect(() => {
    if (isHumanMode) stopCall(); // the Live model must never talk over a person
  }, [isHumanMode, stopCall]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [conversation.messages, view, isOpen]);

  /** One agent turn, from the chat box or a voice tool call. Resolves with the reply text; never throws. */
  async function runTurn(text: string, via: Channel): Promise<string> {
    if (!sessionId) return AGENT_FAILED;
    if (via === "voice" && conversation.mode === "human") return PERSON_IN_CHAT;
    if (busyRef.current) return AGENT_BUSY;
    busyRef.current = true;
    const controller = new AbortController();
    abortRef.current = controller;
    setConversation((c) => startTurn(c, text, via));
    const slowTimer = setTimeout(() => setConversation(markSlow), SLOW_AFTER_MS);
    let reply = "";
    let typeIdentity = false;
    try {
      for await (const event of streamChat(sessionId, text, controller.signal)) {
        if (event.event === "token") reply += event.data.text;
        if (event.event === "done") typeIdentity = event.data.type_identity === true;
        setConversation((c) => applyEvent(c, event));
      }
    } catch (error: unknown) {
      if (controller.signal.aborted) return AGENT_FAILED;
      const retryable = error instanceof ChatRequestError ? error.retryable : true;
      const message = error instanceof Error ? error.message : "Something went wrong. Please try again.";
      setConversation((c) => failTurn(c, { code: "network", message, retryable }));
      return error instanceof ChatRequestError ? message : AGENT_FAILED;
    } finally {
      clearTimeout(slowTimer);
      busyRef.current = false;
    }
    // A stream that closed without `done` must not leave the input locked.
    setConversation((c) => (c.busy ? failTurn(c, { code: "incomplete", message: "The reply was cut off.", retryable: true }) : c));
    if (!reply) return AGENT_FAILED;
    if (via === "voice" && typeIdentity) showComposer(); // details are typed, not spoken (log D76)
    return via === "voice" ? voiceReply(reply, typeIdentity) : reply;
  }

  /** Back to the chat view with the cursor in the message box; the call keeps running. */
  function showComposer() {
    setView("chat");
    requestAnimationFrame(() => document.getElementById("composer")?.focus());
  }

  function send(text: string) {
    if (!conversation.busy) void runTurn(text, "chat");
  }

  // The home page's "Try this" buttons open the chat and send their question (lib/askAgent).
  const sendRef = useRef(send);
  useEffect(() => {
    sendRef.current = send;
  });
  useEffect(
    () =>
      onAskAgent((message) => {
        setIsOpen(true);
        setView("chat");
        sendRef.current(message);
      }),
    [],
  );

  function startVoice() {
    if (isHumanMode) return;
    setView("voice");
    call.start(); // still inside the mic click
  }

  /** A chat with messages needs a second tap, so one mis-tap on a phone can't wipe it (log D97). */
  function requestReset() {
    if (hasChat && !isConfirmingReset) {
      setIsConfirmingReset(true);
      return;
    }
    setIsConfirmingReset(false);
    resetSession();
  }

  /** Escape leaves the team, trace or voice view, then closes the panel. A voice call keeps running. */
  function onDialogKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") {
      event.preventDefault();
      if (view === "chat") setIsOpen(false);
      else setView("chat");
      return;
    }
    if (event.key !== "Tab" || !isNarrow || !dialogRef.current) return;
    const focusable = Array.from(dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE));
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (!first || !last) return;
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function resetSession() {
    call.stop();
    abortRef.current?.abort();
    resetSessionId();
    setConversation(initialConversation());
    setView("chat");
  }

  const lastIndex = conversation.messages.length - 1;
  // Asked once the AI has answered something and the chat is quiet; not while a person has it (log D68).
  const canRate = Boolean(sessionId) && !conversation.busy && conversation.mode === "bot"
    && conversation.messages.some((m) => m.role === "assistant" && m.text !== "");
  const lastPrompt = conversation.lastPrompt;
  const retry = lastPrompt ? () => send(lastPrompt) : undefined;
  const title = view === "team" ? "Support team view" : view === "voice" ? "Voice call" : isHumanMode ? `${conversation.humanAgent ?? "Our team"} (Support team)` : "Support Agent";
  // Screen readers hear each finished reply once, not every token (log D97).
  const lastMessage = conversation.messages[lastIndex];
  const announcement = !conversation.busy && lastMessage && lastMessage.role !== "user" ? lastMessage.text.replace(CITATION_MARK, "") : "";
  const subtitle = view === "team" ? "Demo: act as the people behind the AI." : isHumanMode ? "A person from our team is in this chat." : "AI assistant. Answers questions and routes requests to our team.";

  return (
    <>
      {isOpen && (
        <div
          ref={dialogRef}
          role="dialog"
          aria-label="Support chat"
          aria-modal={isNarrow || undefined}
          onKeyDown={onDialogKeyDown}
          className="animate-pop-in fixed inset-0 z-50 flex flex-col overflow-hidden bg-surface text-fg shadow-2xl sm:inset-auto sm:right-6 sm:bottom-24 sm:h-[min(680px,calc(100dvh-8rem))] sm:w-[400px] sm:rounded-2xl sm:border sm:border-line"
        >
          <header className="flex items-center gap-2 border-b border-line px-3 py-2.5">
            {view !== "chat" ? (
              <IconButton label="Back to chat" onClick={() => setView("chat")}>
                <path d="M15 6l-6 6 6 6" />
              </IconButton>
            ) : (
              <div className="bg-gradient-accent flex size-8 shrink-0 items-center justify-center rounded-lg text-sm font-bold text-white">S</div>
            )}
            <div className="min-w-0">
              <h2 className="text-sm font-semibold">{title}</h2>
              <p className="truncate text-[11px] text-muted">{subtitle}</p>
            </div>
            <div className="ml-auto flex shrink-0 gap-1">
              <IconButton label="Support team view" text="Team" isPressed={view === "team"} onClick={() => setView(view === "team" ? "chat" : "team")}>
                <path d="M16 19v-1a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v1M9 10a3 3 0 1 0 0-6 3 3 0 0 0 0 6M22 19v-1a4 4 0 0 0-3-3.9M16 4.1a3 3 0 0 1 0 5.8" />
              </IconButton>
              {isConfirmingReset ? (
                <button onClick={requestReset} className="h-8 rounded-lg bg-surface-2 px-2 text-xs font-medium text-fg">
                  Start over?
                </button>
              ) : (
                <IconButton label="New session" onClick={requestReset}>
                  <path d="M4 12a8 8 0 1 0 2.3-5.6M4 4v4h4" />
                </IconButton>
              )}
              <IconButton label="Show trace" text="Trace" isPressed={view === "trace"} onClick={() => setView(view === "trace" ? "chat" : "trace")}>
                <path d="M4 20V10M10 20V4M16 20v-7M22 20H2" />
              </IconButton>
              <IconButton label="Close chat" onClick={() => setIsOpen(false)}>
                <path d="M6 6l12 12M18 6L6 18" />
              </IconButton>
            </div>
          </header>
          <div className="sr-only" aria-live="polite">{announcement}</div>

          {view === "trace" && (
            <div className="min-h-0 flex-1">
              <TraceDrawer turns={conversation.turns} session={sessionTotals(conversation)} sessionId={sessionId} />
            </div>
          )}

          {view === "team" && <TeamPanel sessionId={sessionId} isTakenOver={isHumanMode} hasChat={hasChat} />}

          {view === "voice" && <VoicePanel call={call} canStart={Boolean(sessionId)} />}

          {view === "chat" && (
            <>
              <div className="min-h-0 flex-1 overflow-y-auto">
                <div className="flex flex-col gap-4 px-3 py-4">
                  {conversation.messages.length === 0 && <EmptyState onPick={send} isDisabled={!sessionId} />}
                  {conversation.messages.map((m, i) => (
                    <Fragment key={m.id}>
                      <MessageBubble
                        message={m}
                        live={conversation.busy && i === lastIndex}
                        onRetry={i === lastIndex && !conversation.busy ? retry : undefined}
                      />
                      {m.hints.map((hint) => (
                        <button key={hint} onClick={() => setView(hint)} className="-mt-2 self-start rounded-full border border-line px-3 py-1 text-xs text-muted transition hover:border-accent hover:text-accent">
                          {HINT_LABELS[hint]}
                        </button>
                      ))}
                    </Fragment>
                  ))}
                  {conversation.slow && (
                    <p role="status" className="px-1 text-xs text-muted">
                      Waking up the demo server. On the free plan this can take up to a minute.
                    </p>
                  )}
                  <div ref={endRef} />
                </div>
              </div>
              {call.isActive && (
                <button onClick={() => setView("voice")} className="border-t border-line bg-surface-2 px-3 py-1.5 text-left text-xs text-ok">
                  Voice call in progress. Tap to return.
                </button>
              )}
              {canRate && <FeedbackBar key={sessionId} sessionId={sessionId} />}
              <Composer disabled={conversation.busy || !sessionId} onSend={send} onMic={isHumanMode ? undefined : startVoice} />
            </>
          )}
        </div>
      )}

      <button
        ref={launcherRef}
        onClick={() => setIsOpen((o) => !o)}
        aria-label={isOpen ? "Close support chat" : "Open support chat"}
        aria-expanded={isOpen}
        className={`bg-gradient-accent fixed right-5 bottom-5 z-50 size-14 items-center justify-center rounded-full text-white shadow-lg shadow-accent/30 transition hover:scale-105 sm:right-6 sm:bottom-6 ${isOpen ? "hidden sm:flex" : "flex"}`}
      >
        {call.isActive && !isOpen && <span aria-hidden className="absolute top-0 right-0 size-3.5 animate-pulse rounded-full border-2 border-bg bg-ok" />}
        <svg aria-hidden viewBox="0 0 24 24" className="size-6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          {isOpen ? <path d="M6 6l12 12M18 6L6 18" /> : <path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z" />}
        </svg>
      </button>
    </>
  );
}

interface IconButtonProps {
  label: string;
  onClick: () => void;
  isPressed?: boolean;
  text?: string; // shown beside the icon on wider screens
  children: ReactNode;
}

function IconButton({ label, onClick, isPressed, text, children }: IconButtonProps) {
  return (
    <button
      onClick={onClick}
      aria-label={label}
      title={label}
      aria-pressed={isPressed}
      className={`flex h-8 min-w-8 items-center justify-center gap-1 rounded-lg transition ${text ? "sm:px-2" : ""} hover:bg-surface-2 ${isPressed ? "bg-surface-2 text-accent" : "text-muted"}`}
    >
      <svg aria-hidden viewBox="0 0 24 24" className="size-4.5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        {children}
      </svg>
      {text && <span aria-hidden className="hidden text-xs font-medium sm:inline">{text}</span>}
    </button>
  );
}

function EmptyState({ onPick, isDisabled }: { onPick: (text: string) => void; isDisabled: boolean }) {
  return (
    <div className="py-4 text-center">
      <div className="bg-gradient-accent mx-auto mb-3 flex size-12 items-center justify-center rounded-2xl text-lg font-bold text-white shadow-lg shadow-accent/25">S</div>
      <h3 className="text-base font-semibold">How can we help?</h3>
      <p className="mt-1 text-xs text-muted">Type a question, tap the mic to talk, or try one of these.</p>
      <p className="mt-1 text-[11px] text-muted">{RESET_NOTE}</p>
      <div className="mt-4 grid gap-2 text-left">
        {SUGGESTIONS.map((s) => (
          <button
            key={s}
            disabled={isDisabled}
            onClick={() => onPick(s)}
            className="rounded-xl border border-line bg-surface px-3 py-2.5 text-sm transition hover:border-accent hover:bg-surface-2 disabled:opacity-50"
          >
            {s}
          </button>
        ))}
      </div>
    </div>
  );
}
