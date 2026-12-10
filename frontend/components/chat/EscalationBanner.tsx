import type { Escalation } from "@/lib/conversation";

/** No reason or priority: they would tell the customer the policy check's verdict or a risk hold (log D43).
 * Both are in the trace and the agent console. */
export function EscalationBanner({ escalation }: { escalation: Escalation }) {
  return (
    <div role="status" className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-xs">
      <div className="font-semibold text-warn">Passed to a person on our team</div>
      {escalation.ticket_id && (
        <div className="mt-0.5 text-muted">
          Ticket <span className="font-mono">{escalation.ticket_id}</span>
        </div>
      )}
    </div>
  );
}
