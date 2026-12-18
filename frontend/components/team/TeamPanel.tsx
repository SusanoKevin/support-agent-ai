"use client";
import { useCallback, useEffect, useState } from "react";
import { decide, defaultNote, fetchTickets, handBack, pickUp, sendAsTeam, takeOver, triageSummary, type Briefing, type Decision, type TeamTicket } from "@/lib/team";

const REFRESH_MS = 5000; // 12 handoff calls a minute, well under the server's 120

interface Props {
  sessionId: string | null;
  isTakenOver: boolean;
  hasChat: boolean;
}

/** Demo only: plays the support team's side, through the same handoff API a helpdesk would call. */
export function TeamPanel({ sessionId, isTakenOver, hasChat }: Props) {
  const [tickets, setTickets] = useState<TeamTicket[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [isBusy, setIsBusy] = useState(false);
  // What this panel just did, shown at once; the widget's own poll catches up within seconds.
  const [ownsChat, setOwnsChat] = useState<boolean | null>(null);
  const hasChatNow = ownsChat ?? isTakenOver;

  const refresh = useCallback(() => {
    fetchTickets().then(setTickets, (e: Error) => setError(e.message));
  }, []);
  // The panel is mounted only while it is visible, so a new ticket shows without pressing Refresh (log D107).
  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, REFRESH_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  async function act(action: () => Promise<unknown>, onDone?: () => void) {
    setIsBusy(true);
    setError(null);
    try {
      await action();
      onDone?.();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong.");
    } finally {
      setIsBusy(false);
      refresh();
    }
  }

  const open = tickets.filter((t) => t.status === "open");
  const closed = tickets.filter((t) => t.status !== "open");

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-3 py-3 text-xs">
      <p className="rounded-lg border border-line bg-surface-2 px-3 py-2 text-muted">
        Demo: you are now the support team. These buttons call the same handoff API a helpdesk, CRM or ITSM tool would.
        Decisions show up in the customer&apos;s chat within a few seconds.
      </p>

      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}

      <section className="mt-4">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold">Tickets the AI filed</h3>
          <button onClick={refresh} className="text-muted hover:text-fg">Refresh</button>
        </div>
        {open.length === 0 && <p className="mt-2 text-muted">No open tickets. Ask the agent for a refund in the chat, then come back.</p>}
        {open.map((t) => <OpenTicket key={t.id} ticket={t} isBusy={isBusy} onDecide={(d, note) => act(() => decide(t.id, d, note, t.refund?.amountUsd ?? null))} onPickUp={() => act(() => pickUp(t.id))} />)}
        {closed.map((t) => (
          <div key={t.id} className="mt-2 rounded-lg border border-line px-3 py-2 text-muted">
            {t.id}: {t.summary}. {t.resolution ? `${t.resolution.decision} by ${t.resolution.reviewer}` : t.status}
          </div>
        ))}
      </section>

      <section className="mt-5">
        <h3 className="text-sm font-semibold">This chat</h3>
        {!hasChat || !sessionId ? (
          <p className="mt-2 text-muted">Start a chat first.</p>
        ) : hasChatNow ? (
          <TakenOver isBusy={isBusy} onSend={(text) => act(() => sendAsTeam(sessionId, text))} onRelease={() => act(() => handBack(sessionId), () => setOwnsChat(false))} />
        ) : (
          <button disabled={isBusy} onClick={() => act(() => takeOver(sessionId), () => setOwnsChat(true))} className="mt-2 rounded-lg bg-accent px-3 py-1.5 font-medium text-on-accent disabled:opacity-50">
            Take over from the AI
          </button>
        )}
      </section>
    </div>
  );
}

function OpenTicket({ ticket, isBusy, onDecide, onPickUp }: { ticket: TeamTicket; isBusy: boolean; onDecide: (d: Decision, note: string) => void; onPickUp: () => void }) {
  const isRefund = ticket.refund !== null;
  const [decision, setDecision] = useState<Decision>(isRefund ? "approve" : "resolve");
  const [note, setNote] = useState(defaultNote(decision, ticket.refund?.amountUsd ?? null));

  function pick(d: Decision) {
    setDecision(d);
    setNote(defaultNote(d, ticket.refund?.amountUsd ?? null));
  }

  return (
    <div className="mt-2 rounded-lg border border-line px-3 py-2">
      <p className="font-medium">{ticket.summary}</p>
      <p className="mt-0.5 text-muted">{ticket.id} · {ticket.customer} · {ticket.team} · {ticket.priority}</p>
      {ticket.pickedUpBy ? (
        <p className="mt-1 text-muted">Picked up by {ticket.pickedUpBy}</p>
      ) : (
        <button disabled={isBusy} onClick={onPickUp} className="mt-1.5 rounded-lg border border-line px-2.5 py-1 font-medium transition hover:border-accent hover:text-accent disabled:opacity-50">
          Pick up (tells the customer)
        </button>
      )}
      {ticket.customerWaiting && (
        <p role="status" className="mt-1.5 rounded-md border border-warn/40 bg-warn/10 px-2 py-1 text-warn">
          The customer has asked for an update three times. Take over the chat below to reply.
        </p>
      )}
      {ticket.briefing && <BriefingView briefing={ticket.briefing} />}
      {isRefund && <p className="mt-1">AI triage: {triageSummary(ticket)}</p>}
      {isRefund && (
        <div className="mt-2 flex gap-3">
          {(["approve", "deny"] as const).map((d) => (
            <label key={d} className="flex items-center gap-1">
              <input type="radio" checked={decision === d} onChange={() => pick(d)} /> {d === "approve" ? "Approve" : "Deny"}
            </label>
          ))}
        </div>
      )}
      <label className="mt-2 block text-muted">
        Note to the customer
        <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} className="mt-1 w-full rounded-md border border-line bg-surface p-1.5 text-fg" />
      </label>
      <button disabled={isBusy || !note.trim()} onClick={() => onDecide(decision, note.trim())} className="mt-2 rounded-lg bg-accent px-3 py-1.5 font-medium text-on-accent disabled:opacity-50">
        {decision === "approve" ? "Approve refund" : decision === "deny" ? "Deny refund" : "Resolve"}
      </button>
    </div>
  );
}

/** The handoff briefing, so the person answers without asking the customer to repeat anything (log D69). */
function BriefingView({ briefing }: { briefing: Briefing }) {
  const rows: [string, string][] = [
    ["Problem", briefing.problem],
    ["Latest message", briefing.latest === briefing.problem ? "" : briefing.latest],
    ["Why now", briefing.whyNow],
    ["Identity", briefing.identity],
    ["Checked", briefing.checked.join("; ")],
    ["Mood", briefing.mood],
    ["Conduct", briefing.conduct],
    ["Pushed back", briefing.pushback > 0 ? `${briefing.pushback} time${briefing.pushback === 1 ? "" : "s"}` : ""],
    ["Earlier tickets", briefing.earlier.map((t) => `${t.id} (${t.status})`).join(", ")],
  ];
  return (
    <div className="mt-2 rounded-md bg-surface-2 px-2.5 py-2">
      <dl className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5">
        {rows.filter(([, value]) => value).map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-muted">{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {briefing.told.length > 0 && (
        <details className="mt-1">
          <summary className="cursor-pointer text-muted">What the AI already told them ({briefing.told.length})</summary>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">
            {briefing.told.map((line, i) => <li key={i}>{line}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}

function TakenOver({ isBusy, onSend, onRelease }: { isBusy: boolean; onSend: (text: string) => void; onRelease: () => void }) {
  const [text, setText] = useState("");
  return (
    <div className="mt-2">
      <p className="text-muted">You have this chat. The AI stays silent until you hand it back.</p>
      <textarea value={text} onChange={(e) => setText(e.target.value)} rows={2} placeholder="Reply to the customer as the support team" className="mt-2 w-full rounded-md border border-line bg-surface p-1.5" />
      <div className="mt-1 flex gap-2">
        <button disabled={isBusy || !text.trim()} onClick={() => { onSend(text.trim()); setText(""); }} className="rounded-lg bg-accent px-3 py-1.5 font-medium text-on-accent disabled:opacity-50">
          Send
        </button>
        <button disabled={isBusy} onClick={onRelease} className="rounded-lg border border-line px-3 py-1.5 disabled:opacity-50">
          Hand back to the AI
        </button>
      </div>
    </div>
  );
}
