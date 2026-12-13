"""Agent state machine runner: one customer message in, a stream of events out.

Nodes live in `nodes.py`. This module loads the session, runs nodes until END, emits
status and trace events around each one, enforces the step limit, and saves the session.
"""

import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace

from app.agent import nodes, templates
from app.agent.alerts import Alert
from app.agent.deps import Deps
from app.agent.llm import LLMError, Usage
from app.agent.metrics import TurnMetric
from app.agent.pricing import cost_usd
from app.agent.state import HISTORY_TURNS, STATUS_LABELS, AgentState, Node, finish_turn, start_turn
from app.events import DoneEvent, ErrorEvent, EscalationEvent, Event, StatusEvent, TraceEvent

logger = logging.getLogger(__name__)

NodeFn = Callable[[AgentState, Deps], Awaitable[nodes.Step]]

NODES: dict[Node, NodeFn] = {
    Node.CLASSIFY_INTENT: nodes.classify_intent,
    Node.VERIFY_ACCOUNT: nodes.verify_account_node,
    Node.RETRIEVE_POLICY: nodes.retrieve_policy_node,
    Node.DECIDE_ACTION: nodes.decide_action,
    Node.FILE_REFUND_REQUEST: nodes.file_refund_request_node,
    Node.ESCALATE: nodes.escalate_node,
    Node.RESPOND: nodes.respond,
}
# Escalating and responding always get to run, so a long turn still ends with a handoff.
ALWAYS_RUN = frozenset({Node.ESCALATE, Node.RESPOND})
HARD_STOP_EXTRA_STEPS = 3
COST_DECIMALS = 6


def _trace(node: Node, started: float, usage: tuple[Usage, ...] = ()) -> TraceEvent:
    """One drawer row per step. A step that retried a model call sums both calls."""
    models = sorted({u.model for u in usage})
    return TraceEvent(
        step=node, latency_ms=round((time.perf_counter() - started) * 1000, 1),
        model=", ".join(models) or None,
        tokens_in=sum(u.tokens_in for u in usage), tokens_out=sum(u.tokens_out for u in usage),
        cost_usd=round(sum(cost_usd(u) for u in usage), COST_DECIMALS),
    )


def _guard_steps(state: AgentState, max_steps: int) -> AgentState:
    if state.node == Node.END:
        return state
    if state.steps_taken >= max_steps + HARD_STOP_EXTRA_STEPS:
        return replace(state, node=Node.END, reply=state.reply or templates.MODEL_UNAVAILABLE)
    if state.steps_taken >= max_steps and state.node not in ALWAYS_RUN:
        return replace(state, node=Node.ESCALATE, escalation_reason="max_steps")
    return state


def _turn_metric(deps: Deps, session_id: str, workspace: str, started: float,
                 calls: list[tuple[Node, tuple[Usage, ...]]], events: list[Event],
                 gate_blocks: tuple[str, ...] = ()) -> TurnMetric:
    """Summarise one turn for monitoring (log D62). Reads only events and usage, never the message."""
    configured = {Node.CLASSIFY_INTENT: deps.settings.gemini_classify_model,
                  Node.RESPOND: deps.settings.gemini_answer_model}
    usages = [u for _, step_usage in calls for u in step_usage]
    # The tone review on upset turns (log D89) is neither a fallback nor a second draft.
    drafts = [(node, [u for u in step_usage if u.model != deps.settings.nim_checker_model])
              for node, step_usage in calls]
    return TurnMetric(
        at=deps.now(), workspace_id=deps.workspace_id or workspace, session_id=session_id,
        latency_ms=round((time.perf_counter() - started) * 1000, 1),
        models=tuple(u.model for u in usages),
        used_fallback=any(u.model != configured[node] for node, step_usage in drafts if node in configured
                          for u in step_usage),
        redrafts=sum(max(len(step_usage) - 1, 0) for node, step_usage in drafts if node == Node.RESPOND),
        escalation_reason=next((e.reason for e in events if isinstance(e, EscalationEvent)), None),
        error_code=next((e.code for e in events if isinstance(e, ErrorEvent)), None),
        cost_usd=round(sum(cost_usd(u) for u in usages), COST_DECIMALS),
        gate_blocks=gate_blocks,
    )


async def _alert(deps: Deps, alert: Alert) -> None:
    """Sent after `done`, like metrics: the customer already has the reply, and a failed alert never breaks the chat.
    The flag in the handoff API is set either way (log D77)."""
    try:
        await deps.alerts.send(alert)
    except Exception:
        logger.warning("Could not send the %s alert for session %s", alert.kind, alert.session_id, exc_info=True)


async def _record(deps: Deps, metric: TurnMetric) -> None:
    """Monitoring must never break a chat: a failed write is logged, and the customer already has `done`."""
    try:
        await deps.metrics.record(metric)
    except Exception:
        logger.warning("Could not record turn metrics for session %s", metric.session_id, exc_info=True)


async def run_turn(session_id: str, message: str, deps: Deps, client_ip: str | None = None,
                   workspace_id: str | None = None) -> AsyncIterator[Event]:
    saved = deps.sessions.get(session_id) or AgentState(session_id=session_id)
    workspace = workspace_id or session_id
    message, card_number_hidden = nodes.hide_card_numbers(message)  # before anything stores or reads it (log F25)
    deps.transcripts.append(session_id, workspace, "customer", message, deps.now())
    if saved.mode == "human":  # a human agent has the chat: the AI reads nothing and says nothing (log D41)
        history = (*saved.history, ("customer", message))[-2 * HISTORY_TURNS:]
        deps.sessions.save(replace(saved, history=history))
        yield DoneEvent(session_id=session_id)
        return

    state = start_turn(saved, message, client_ip, card_number_hidden)
    turn_started = time.perf_counter()
    calls: list[tuple[Node, tuple[Usage, ...]]] = []
    seen: list[Event] = []
    gate_blocks: tuple[str, ...] = ()
    if state.ai_stopped:  # ended for abuse: the fixed line, no model call, until a person hands back (log D82)
        state = replace(state, node=Node.RESPOND, reply=templates.AI_STOPPED, small_talk=True)
    elif deps.ai_paused:  # the support team paused the AI: straight to a person, no model call (P21)
        ticket = deps.tickets.get(state.open_ticket_id) if state.open_ticket_id else None
        state = (replace(state, node=Node.RESPOND, reply=templates.awaiting_human(ticket.ticket_id))
                 if ticket is not None and ticket.status == "open"
                 else replace(state, node=Node.ESCALATE, escalation_reason="ai_paused"))
    while True:
        state = _guard_steps(state, deps.settings.agent_max_steps)
        if state.node == Node.END:
            break
        node = state.node
        label = STATUS_LABELS[node]
        yield StatusEvent(step=node, state="started", label=label)
        started = time.perf_counter()
        try:
            step = await NODES[node](state, deps)
        except LLMError as exc:
            yield StatusEvent(step=node, state="failed", label=label)
            yield _trace(node, started)
            error = ErrorEvent(code=exc.code, message="The assistant is temporarily unavailable",
                               retryable=exc.retryable)
            seen.append(error)
            yield error
            state = replace(state, node=Node.RESPOND, reply=templates.MODEL_UNAVAILABLE,
                            steps_taken=state.steps_taken + 1)
            continue
        calls.append((node, step.usage))
        gate_blocks = (*gate_blocks, *step.gate_blocks)
        seen.extend(step.events)
        for event in step.events:
            yield event
        # A tool that failed for good fails its step, even though the node handled it (log B4).
        tool_failed = any(isinstance(e, ErrorEvent) and e.code == "tool_failed" for e in step.events)
        yield StatusEvent(step=node, state="failed" if tool_failed else "completed", label=label)
        yield _trace(node, started, step.usage)
        state = replace(step.state, steps_taken=step.state.steps_taken + 1)

    deps.sessions.save(finish_turn(state, state.reply or ""))
    deps.transcripts.append(session_id, workspace, "assistant", state.reply or "", deps.now(), citations=state.cited)
    yield DoneEvent(session_id=session_id, type_identity=state.asked in nodes.IDENTITY_ASKS)
    if state.customer_waiting and not saved.customer_waiting:
        await _alert(deps, Alert(kind="customer_waiting", session_id=session_id, workspace_id=workspace,
                                 ticket_id=state.open_ticket_id, asks=state.status_asks, at=deps.now().isoformat()))
    if state.ai_stopped and not saved.ai_stopped:  # ended for abuse: the team decides whether to reply (log D82)
        await _alert(deps, Alert(kind="abusive_customer", session_id=session_id, workspace_id=workspace,
                                 ticket_id=state.open_ticket_id, asks=state.abuse_count, at=deps.now().isoformat()))
    await _record(deps, _turn_metric(deps, session_id, workspace, turn_started, calls, seen, gate_blocks))
