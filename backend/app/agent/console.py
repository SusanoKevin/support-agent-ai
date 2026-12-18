"""What a person on the support team can do through the handoff API (log D40, D41).

Reached only through the token-checked `/api/agent/*` routes, which a helpdesk, CRM or ITSM tool calls; never
by the model. Every call is scoped to one demo company (`deps.workspace_id`) and made by a named `Actor`.
Who may do what (roles, approval limits, audit) belongs to the tool that integrates this API. Human decisions
are the only path that writes a refund, and the only text that may tell a customer an outcome, because a
person made it.
"""

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Literal

from app.agent import pii, templates
from app.agent.deps import Deps
from app.agent.state import HISTORY_TURNS, AgentState
from app.tools.accounts import Account, find_account
from app.tools.actions import decide_refund, resolve_ticket
from app.tools.base import ToolResult
from app.tools.notifications import notify_account_holder
from app.tools.stores import Ticket

RECENT_CONVERSATIONS = 50
# A taken-over chat with no word from its agent for this long goes back to the AI, so nobody is stranded (P18).
IDLE_HANDBACK = timedelta(minutes=10)
PRIORITY_ORDER = {"high": 0, "normal": 1, "low": 2}
CustomerRole = Literal["human_agent", "system"]


class ConsoleError(Exception):
    """A request the console cannot carry out. `status` is the HTTP status the route returns."""

    def __init__(self, status: int, reason: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.data = data or {}


@dataclass(frozen=True)
class Actor:
    """The person acting, as the integrating tool names them from its own sign-in."""

    name: str


def _customer(account: Account | None) -> dict[str, Any] | None:
    if account is None:
        return None
    return {"user_id": account.user_id, "name": account.name, "email": account.email, "tier": account.tier,
            "contract_status": account.contract_status}


def _ticket_row(ticket: Ticket) -> dict[str, Any]:
    customer = _customer(find_account(ticket.user_id)) if ticket.user_id else None
    return {**ticket.as_dict(), "customer": customer, "session_id": ticket.packet.get("session_id")}


def _waiting(state: AgentState | None) -> bool:
    """The customer chased their ticket three times and no person has the chat yet (log D77)."""
    return state is not None and state.customer_waiting and state.mode == "awaiting_human"


def list_tickets(deps: Deps) -> list[dict[str, Any]]:
    """Open first, then by priority, then the customer who has waited longest (P25)."""
    tickets = sorted(deps.tickets.all(), key=lambda t: t.created_at)
    tickets.sort(key=lambda t: (t.status != "open", PRIORITY_ORDER[t.priority]))
    return [{**_ticket_row(t), "customer_waiting": _ticket_waiting(deps, t)} for t in tickets]


def _ticket_waiting(deps: Deps, ticket: Ticket) -> bool:
    """Shown on the ticket card, worked out from the chat; nothing is written to the ticket (log D77)."""
    session_id = ticket.packet.get("session_id")
    state = deps.sessions.get(session_id) if session_id else None
    return _waiting(state) and state.open_ticket_id == ticket.ticket_id


def locate(deps: Deps, ticket_id: str) -> Ticket:
    ticket = deps.tickets.get(ticket_id)
    if ticket is None:
        raise ConsoleError(404, "ticket_not_found")
    return ticket


def _owns(deps: Deps, session_id: str) -> bool:
    transcript = deps.transcripts.get(session_id)
    return transcript is not None and transcript.workspace_id == deps.workspace_id


def _session(deps: Deps, session_id: str) -> AgentState:
    """A chat in this visitor's company. Any other session reads as not found."""
    state = deps.sessions.get(session_id)
    if state is None or not _owns(deps, session_id):
        raise ConsoleError(404, "conversation_not_found")
    return state


def list_conversations(deps: Deps) -> list[dict[str, Any]]:
    rows = []
    for transcript in deps.transcripts.recent_for(deps.workspace_id, RECENT_CONVERSATIONS):
        hand_back_if_idle(deps, transcript.session_id)
        state = deps.sessions.get(transcript.session_id)
        last = transcript.entries[-1] if transcript.entries else None
        rows.append({
            "session_id": transcript.session_id, "updated_at": transcript.updated_at.isoformat(),
            "mode": state.mode if state else "bot", "human_agent": state.human_agent if state else None,
            "customer": _customer(state.account if state else None),
            "open_ticket_id": state.open_ticket_id if state else None,
            "customer_waiting": _waiting(state),
            "last_message": last.text[:140] if last else "",
        })
    return rows


def conversation(deps: Deps, session_id: str) -> dict[str, Any]:
    state = _session(deps, session_id)
    transcript = deps.transcripts.get(session_id)
    tickets = [t for t in deps.tickets.all() if t.packet.get("session_id") == session_id]
    return {
        "session_id": session_id, "mode": state.mode, "human_agent": state.human_agent,
        "account": _customer(state.account), "open_ticket_id": state.open_ticket_id,
        "customer_waiting": _waiting(state),
        "entries": [e.as_dict() for e in transcript.entries] if transcript else [],
        "tickets": [_ticket_row(t) for t in sorted(tickets, key=lambda t: t.created_at)],
    }


def _post(deps: Deps, state: AgentState, role: CustomerRole, text: str, author: str | None = None,
          history_role: str | None = None) -> AgentState:
    """Adds a line the customer will see, and to the prompt history so the AI knows after a hand back."""
    deps.transcripts.append(state.session_id, deps.workspace_id, role, text, deps.now(), author=author)
    history = (*state.history, (history_role or "update", text))[-2 * HISTORY_TURNS:]
    return replace(state, history=history)


def _guard_owner(actor: Actor, state: AgentState) -> None:
    if state.mode == "human" and state.human_agent and state.human_agent != actor.name:
        raise ConsoleError(409, "taken_by", {"human_agent": state.human_agent})


def take_over(deps: Deps, actor: Actor, session_id: str, force: bool = False) -> AgentState:
    state = _session(deps, session_id)
    if not force:
        _guard_owner(actor, state)
    state = replace(_post(deps, state, "system", templates.human_joined(actor.name)), mode="human",
                    human_agent=actor.name, customer_waiting=False)
    deps.sessions.save(state)
    return state


def send_message(deps: Deps, actor: Actor, session_id: str, text: str) -> AgentState:
    state = _session(deps, session_id)
    if state.mode != "human":
        raise ConsoleError(409, "not_taken_over")
    _guard_owner(actor, state)
    state = _post(deps, state, "human_agent", text.strip(), author=actor.name, history_role="human agent")
    deps.sessions.save(state)
    return state


def _ticket_still_open(deps: Deps, ticket_id: str | None) -> bool:
    ticket = deps.tickets.get(ticket_id) if ticket_id else None
    return ticket is not None and ticket.status == "open"


def release(deps: Deps, session_id: str) -> AgentState:
    state = _session(deps, session_id)
    if state.mode != "human":
        raise ConsoleError(409, "not_taken_over")
    still_open = _ticket_still_open(deps, state.open_ticket_id)
    state = replace(_post(deps, state, "system", templates.HANDED_BACK),
                    mode="awaiting_human" if still_open else "bot", human_agent=None, ai_stopped=False, abuse_count=0,
                    open_ticket_id=state.open_ticket_id if still_open else None)
    deps.sessions.save(state)
    return state


def _invoice_id(ticket: Ticket) -> str:
    charge_id = ticket.packet.get("charge_id")
    charges = (ticket.packet.get("records_checked") or {}).get("charges", ())
    return next((c["invoice_id"] for c in charges if c["charge_id"] == charge_id), charge_id or "")


def _apply(deps: Deps, actor: Actor, ticket: Ticket, decision: str, amount_usd: float | None, note: str,
           internal_note: str) -> ToolResult:
    if decision == "resolve":
        return resolve_ticket(deps.tickets, ticket_id=ticket.ticket_id, reviewer=actor.name, note=note,
                              now=deps.now(), internal_note=internal_note)
    return decide_refund(deps.tickets, deps.ledger, deps.records, ticket_id=ticket.ticket_id, reviewer=actor.name,
                         decision=decision, amount_usd=amount_usd, note=note, today=deps.today(), now=deps.now(),
                         internal_note=internal_note)


def _tell_account_holder(deps: Deps, ticket: Ticket, data: dict[str, Any], note: str) -> None:
    """Email on file. A failed notice never undoes a decision (same rule as B1)."""
    refund = data["refund"]
    kind = "refund_approved" if refund else "refund_denied"
    try:
        notify_account_holder(ticket.user_id, kind, refund["amount_usd"] if refund else 0.0, _invoice_id(ticket),
                              refund["refund_id"] if refund else ticket.ticket_id, deps.outbox, deps.today(),
                              note=note)
    except Exception:  # noqa: BLE001 - the outbox is a stand-in for an email provider; the decision stands
        return


def decide(deps: Deps, actor: Actor, ticket_id: str, decision: str, amount_usd: float | None, note: str,
           internal_note: str = "") -> dict[str, Any]:
    ticket = locate(deps, ticket_id)
    result = _apply(deps, actor, ticket, decision, amount_usd, note, internal_note)
    if not result.ok:
        raise ConsoleError(409, result.data["reason"], result.data)
    data = result.data
    if decision != "resolve" and ticket.user_id:
        _tell_account_holder(deps, ticket, data, note)

    session_id = ticket.packet.get("session_id")
    state = deps.sessions.get(session_id) if session_id and _owns(deps, session_id) else None
    if state is not None:
        text = templates.decision_update(ticket.ticket_id, ticket.team, decision, actor.name, note.strip(),
                                         data["refund"], _invoice_id(ticket))
        state = _post(deps, state, "system", text)
        if state.mode != "human" and state.open_ticket_id == ticket.ticket_id:
            state = replace(state, mode="bot", open_ticket_id=None)
        deps.sessions.save(state)
    return data


def pick_up(deps: Deps, actor: Actor, ticket_id: str) -> dict[str, Any]:
    """A person starts on the ticket: the customer is told who, once, and the "customer waiting" flag clears
    (log D78). Picking it up again is a no-op; someone else picking it up is refused, like a takeover."""
    ticket = locate(deps, ticket_id)
    if ticket.status != "open":
        raise ConsoleError(409, "ticket_closed")
    if ticket.picked_up_by == actor.name:
        return _ticket_row(ticket)
    if ticket.picked_up_by is not None:
        raise ConsoleError(409, "picked_up_by", {"picked_up_by": ticket.picked_up_by})
    ticket = replace(ticket, picked_up_by=actor.name)
    deps.tickets.save(ticket)
    session_id = ticket.packet.get("session_id")
    state = deps.sessions.get(session_id) if session_id and _owns(deps, session_id) else None
    if state is not None:
        if state.mode != "human":  # a person who took over the chat is already talking to the customer
            state = _post(deps, state, "system", templates.picked_up(actor.name, ticket.team, ticket.ticket_id))
        deps.sessions.save(replace(state, customer_waiting=False))
    return _ticket_row(ticket)


def settings(deps: Deps) -> dict[str, Any]:
    return {"ai_paused": deps.ai_paused}


def set_ai_paused(deps: Deps, paused: bool) -> dict[str, Any]:
    if deps.workspaces is not None:
        deps.workspaces.stores_for(deps.workspace_id).settings.set_ai_paused(paused)
    return {"ai_paused": paused}


def hand_back_if_idle(deps: Deps, session_id: str) -> bool:
    """Returns True if the chat's agent had gone quiet and the chat went back to the AI (P18)."""
    state = deps.sessions.get(session_id)
    transcript = deps.transcripts.get(session_id)
    if state is None or state.mode != "human" or transcript is None:
        return False
    last_agent = max((e.at for e in transcript.entries if e.role in ("human_agent", "system")), default=None)
    if last_agent is None or deps.now() - last_agent < IDLE_HANDBACK:
        return False
    scoped = deps.for_workspace(transcript.workspace_id)
    still_open = _ticket_still_open(scoped, state.open_ticket_id)
    state = replace(_post(scoped, state, "system", templates.HANDED_BACK),
                    mode="awaiting_human" if still_open else "bot", human_agent=None,
                    open_ticket_id=state.open_ticket_id if still_open else None)
    deps.sessions.save(state)
    return True


def updates(deps: Deps, session_id: str, after_seq: int) -> dict[str, Any]:
    """What the customer's widget polls for: human messages and decisions, never other sessions' data."""
    state = deps.sessions.get(session_id)
    entries = [e.as_dict() for e in deps.transcripts.since(session_id, after_seq)
               if e.role in ("human_agent", "system")]
    return {"mode": state.mode if state else "bot", "human_agent": state.human_agent if state else None,
            "entries": entries}


def history(deps: Deps, session_id: str) -> dict[str, Any]:
    """Everything the customer already saw in this chat, so a reloaded widget can show it again. Transcript text
    only: the triage verdict lives on the ticket and never enters the transcript (log D40). Emails and the card digits
    the customer typed are hidden, since the session id is the only key (log D96)."""
    state = deps.sessions.get(session_id)
    transcript = deps.transcripts.get(session_id)
    return {"mode": state.mode if state else "bot", "human_agent": state.human_agent if state else None,
            "entries": [{**e.as_dict(), "text": pii.for_display(e.text, hide_digits=e.role == "customer")}
                        for e in transcript.entries] if transcript else []}


def in_human_mode(deps: Deps, session_id: str) -> bool:
    state = deps.sessions.get(session_id)
    return state is not None and state.mode == "human"
