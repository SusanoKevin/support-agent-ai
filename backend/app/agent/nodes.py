"""One function per state machine node. Each takes a state and returns a new state plus events.

The model labels the message (classify_intent) and writes grounded answers (respond).
Every routing and escalation decision below is plain code. The AI has no authority (log D40):
a refund request is checked against policy, filed as a ticket for a human agent, and nothing more.
"""

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from types import MappingProxyType
from typing import Any

from app.agent import checker, pii, templates
from app.agent.deps import Deps
from app.agent.guardrails import (
    CITATION, detail_gate, drop_invented_ack, grounding_gate, identity_ask_gate, normalize_citations, promise_gate, retrieval_gate, reword_gate,
    tone_gate,
)
from app.agent.llm import LLMError, Usage
from app.agent.risk import FAST_REFUND_TURNS, assess_risk
from app.agent.state import (
    ABUSE_LIMIT, ACCOUNT_INTENTS, ACTION_INTENTS, FRUSTRATION_LIMIT, MAX_CHARGE_MISSES, MAX_DISPUTES, MAX_IDENTITY_ATTEMPTS,
    MAX_REPLY_REPEATS, AgentState, Node, recent_turns,
)
from app.agent.tool_runner import ToolCall, run_tool
from app.events import ErrorEvent, EscalationEvent, Event, TokenEvent
from app.rag.retriever import Chunk
from app.tools.accounts import find_account, find_by_email, verify_account
from app.tools.actions import check_refund_policy, create_ticket, ticket_priority, ticket_team
from app.tools.billing import get_refund_status, lookup_charges
from app.tools.notifications import notify_account_holder
from app.tools.policies import retrieve_policy

SETTLEMENT_BUSINESS_DAYS = 10
TOKEN_CHUNK_WORDS = 4
REFUND_REASON_MAX_CHARS = 280
REFUND_REASON_MIN_CHARS = 12  # shorter messages ("yes", "do it") say nothing a reviewer can use
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
DIGIT_RUN = re.compile(r"\b\d{4,}\b")
CARD_NUMBER = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")
NON_DIGIT = re.compile(r"\D")
MIN_REFUND_USD = 0.01
THANKS = re.compile(r"\b(thanks|thank you|thank u|thx|ty|cheers|appreciate)", re.IGNORECASE)
QUESTION_WORDS = frozenset({"can", "could", "would", "will", "did", "do", "does", "is", "are", "what", "when", "where",
                            "why", "how", "who", "which"})
MIN_STATEMENT_WORDS = 6  # a longer message labelled small talk is usually a problem described, not chit-chat
APOLOGY = re.compile(r"\b(sorry|apologi[sz]e|not good with)", re.IGNORECASE)
PHONE = re.compile(r"\b(phone|telephone|ring me|ring you|call me|call you|give me a call|they call)\b", re.IGNORECASE)
TICKET_MEANING = re.compile(  # asks what a ticket is, not how one is going ("what's happening with my ticket")
    r"\bwhat(?:['’]s|\s+is|\s+does|\s+do)\s+(?:(?:a|an|the|my|this|that)\s+)?ticket"
    r"(?:\s+(?:number|no\.?|id|reference))?(?:\s+(?:mean|do|for))?\s*[?.!]*\s*$", re.IGNORECASE)
IDENTITY_QUESTION = re.compile(r"\b(pin|last (?:4|four)|digits?|which card|what card|card number|what do you mean)\b",
                               re.IGNORECASE)
# Replies that mean the agent is waiting for identity details.
IDENTITY_ASKS = frozenset({
    templates.ASK_IDENTITY, templates.ASK_LAST4, templates.ASK_EMAIL, templates.EMAIL_INVALID,
    templates.DIGITS_WRONG_LENGTH, templates.IDENTITY_HELP,
    *(templates.identity_not_verified(n) for n in range(1, MAX_IDENTITY_ATTEMPTS)),
})
NEGATIVE_AMOUNT = re.compile(r"(?<![\w-])-\s*\$?\s*\d|\$\s*-\s*\d")  # "-20", "-$20", "$-20"; not "double-charge"
# The policy rule a refund request breaks, as the ticket reason the human agent sees.
RULE_REASONS = {"dispute_open": "open_dispute"}
# Facts for the human agent only. The answer model never sees them, so it cannot tell an impostor
# which signals fired (log D38) or tell a customer how a review will go (log D43).
REVIEWER_ONLY_FACTS = frozenset({"risk", "triage"})
MONTHS = {m: f"{i:02d}" for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"], start=1)}
# A month's full name or abbreviation as a whole word: "October", "oct", "sept". Not "maybe" (log B6).
MONTH_WORD = re.compile(r"\b(" + "|".join([*MONTHS, *(m[:3] for m in MONTHS), "sept"]) + r")\b")
# Where frustration alone hands the chat to a person (log D70). Refund, dispute and identity flows already end with a
# person and the evidence they need, so they finish first; the ticket is raised to high priority instead.
FRUSTRATION_INTENTS = frozenset({"policy_question", "other", "out_of_scope"})
ALERT_AFTER_ASKS = 3  # the third chase tells a person the customer is waiting (log D77)
STATUS_INTENTS = frozenset({"policy_question", "other"})  # a new refund or dispute is handled, not met with a status


@dataclass(frozen=True)
class Step:
    state: AgentState
    events: tuple[Event, ...] = ()
    usage: tuple[Usage, ...] = ()  # one entry per model call this step made
    gate_blocks: tuple[str, ...] = ()  # drafts an answer check sent back or trimmed (log D90)


def _to(state: AgentState, node: Node, **changes: Any) -> AgentState:
    return replace(state, node=node, **changes)


def _reply(state: AgentState, text: str, **changes: Any) -> AgentState:
    return replace(state, node=Node.RESPOND, reply=text, **changes)


def _escalate(state: AgentState, reason: str, **changes: Any) -> AgentState:
    return replace(state, node=Node.ESCALATE, escalation_reason=reason, **changes)


async def _tool(deps: Deps, name: str, fn: Any, kwargs: dict[str, Any]) -> ToolCall:
    return await run_tool(name, fn, kwargs, failure_rate=deps.settings.simulate_tool_failure_rate,
                          rng=deps.rng, retry_delay_s=deps.retry_delay_s)


# --- classify_intent --------------------------------------------------------

async def classify_intent(state: AgentState, deps: Deps) -> Step:
    # The model sees placeholders, never an email or phone number; code restores the one it copies (log D72).
    message = pii.mask(state.user_message)
    turns = pii.mask(_classify_context(state), message.values)
    reply = await deps.llm.classify(message.text, turns.text)
    c = reply.value
    if c.email:
        # Only an email typed in this message counts: a placeholder copied from earlier turns or made up is dropped,
        # or it would read as a different account (log D72).
        email = pii.restore(c.email, message.values)
        c = c.model_copy(update={"email": None if pii.PLACEHOLDER.fullmatch(email.strip()) else email})
    pushed_back = c.disputes_previous_answer and state.last_was_refusal
    state = replace(state, classification=c, dispute_count=state.dispute_count + int(pushed_back),
                    frustrated_turns=state.frustrated_turns + int(c.frustrated))
    if c.frustrated and state.mode == "awaiting_human":  # the open ticket keeps up with the wait (log D83)
        n = state.frustrated_turns  # reset when the ticket was filed, so this counts the wait
        _note_on_ticket(deps, state.open_ticket_id, "mood_waiting",
                        f"Frustrated in {n} message{'' if n == 1 else 's'} while waiting")
    return Step(_route(_refresh_mode(state, deps), deps), usage=(reply.usage,))


def _classify_context(state: AgentState) -> str:
    """Recent turns, plus whether a ticket is open, so "how long?" reads as chasing only when there is something
    to chase (log D74)."""
    if state.mode != "awaiting_human" or state.open_ticket_id is None:
        return recent_turns(state)
    kind = (state.open_ticket_intent or "request").replace("_", " ")
    return f"{recent_turns(state)}\n(Open ticket: {kind})"


def _ticket_status(state: AgentState, deps: Deps, refund: bool, **changes: Any) -> AgentState:
    """The open ticket's status. Asked again, a different fixed reply, and the ticket's briefing records how often
    the customer chased it, so the person sees the pressure (log D74)."""
    asks = state.status_asks + 1
    if asks == 1:
        return _reply(state, templates.ticket_status(state.open_ticket_id, refund), status_asks=asks, **changes)
    ticket = deps.tickets.get(state.open_ticket_id)
    if ticket is not None:
        briefing = {**ticket.packet.get("briefing", {}), "chased": f"Asked for an update {asks} times"}
        deps.tickets.save(replace(ticket, packet=MappingProxyType({**ticket.packet, "briefing": briefing})))
    if asks < ALERT_AFTER_ASKS:
        return _reply(state, templates.ticket_status_again(state.open_ticket_id, refund), status_asks=asks, **changes)
    # From the third ask a person is alerted and can take over; the orchestrator sends it once (log D77).
    text = templates.team_alerted(state.open_ticket_id, refund, already=state.customer_waiting)
    return _reply(state, text, status_asks=asks, customer_waiting=True, **changes)


def _refresh_mode(state: AgentState, deps: Deps) -> AgentState:
    """Back to normal once a human has resolved the open ticket."""
    if state.mode != "awaiting_human" or state.open_ticket_id is None:
        return state
    ticket = deps.tickets.get(state.open_ticket_id)
    if ticket is not None and ticket.status == "open":
        return state
    return replace(state, mode="bot", open_ticket_id=None, open_ticket_intent=None, customer_waiting=False)


def _names_other_account(state: AgentState) -> bool:
    """A verified session gave a different email (log D38)."""
    email = state.classification.email
    return state.account is not None and bool(email) and email.strip().lower() != state.account.email


def _note_tried(state: AgentState, email: str) -> AgentState:
    tried = find_by_email(email)
    if tried is None or tried.user_id in state.accounts_tried:
        return state
    return replace(state, accounts_tried=(*state.accounts_tried, tried.user_id))


def _route(state: AgentState, deps: Deps) -> AgentState:
    intent = state.intent
    if state.classification.abusive:  # before anything else: a boundary, then the AI ends its part (log D82)
        return _abuse(state, deps)
    # Before any other routing: the other account's details are never checked, and no action runs on this one.
    if intent in ACCOUNT_INTENTS | {"provide_identity"} and _names_other_account(state):
        return _reply(_note_tried(state, state.classification.email), templates.LINKED_TO_ANOTHER_ACCOUNT)
    c, message = state.classification, state.user_message
    # No card to check while identity is pending: a person takes over, with the request still attached (log D108).
    if (c.no_card and state.pending is not None and state.account is None
            and intent not in {"security_or_legal", "wants_human"}):
        return _escalate(state, "no_card_identity", classification=state.pending, pending=None, pending_last4=None)
    # "Do you mean my PIN?" while waiting for the details: explain, never file a ticket for it (log D61).
    if state.open_question in IDENTITY_ASKS and not (c.email or c.last4) and IDENTITY_QUESTION.search(message):
        return _reply(state, templates.IDENTITY_HELP, asked=templates.IDENTITY_HELP)
    # "What is a ticket number?" while one is open: explain it, whatever the label (log D87, L54).
    if state.mode == "awaiting_human" and state.open_ticket_id and TICKET_MEANING.search(message):
        return _reply(state, templates.ticket_explained(state.open_ticket_id), small_talk=True)
    if PHONE.search(message) and (intent in {"other", "policy_question"}
                                  or (intent == "wants_human" and state.mode == "awaiting_human")):
        if state.mode == "awaiting_human":
            emailed = state.account is not None and state.open_ticket_intent == "refund_request"
            text = templates.reply_channel(state.open_ticket_id, emailed)
        else:
            text = templates.NO_PHONE_LINE
        if state.account is not None and state.account.tier == "enterprise":  # plans.md: dedicated account manager
            text = f"{text} {templates.ENTERPRISE_MANAGER}"
        return _reply(state, text, small_talk=True)
    # Chasing the open ticket, however it is worded (log D74). A refund ticket's status goes through
    # _refund_status instead, which still reads the ledger (review M1).
    other_ticket = state.open_ticket_intent != "refund_request"
    if (state.mode == "awaiting_human" and state.open_ticket_id and c.asks_ticket_status
            and (intent in STATUS_INTENTS | {"wants_human"} or (intent == "refund_status" and other_ticket))):
        return _ticket_status(state, deps, refund=not other_ticket, small_talk=True)
    # Refund status stays open: it only reads the ledger (review M1).
    if state.mode == "awaiting_human" and intent == "wants_human":
        return _reply(state, templates.person_already_assigned(state.open_ticket_id))
    # The same issue again waits for the person; a different one is handled and gets its own ticket (log D60).
    if state.mode == "awaiting_human" and intent in ACTION_INTENTS and intent == state.open_ticket_intent:
        return _reply(state, templates.awaiting_human(state.open_ticket_id))
    if intent == "wants_human":
        return _escalate(state, "customer_requested_human")
    if intent == "security_or_legal":
        return _escalate(state, "security_or_legal")
    if (state.mode == "bot" and c.frustrated and state.frustrated_turns >= FRUSTRATION_LIMIT
            and intent in FRUSTRATION_INTENTS):
        return _escalate(state, "customer_frustrated")  # before they have to ask (log D70)
    if intent == "out_of_scope":
        return _reply(state, templates.OUT_OF_SCOPE)
    if intent == "other":
        return _other(state)
    if intent == "provide_identity":
        return _to(state, Node.VERIFY_ACCOUNT) if state.account is None else _reply(state, templates.ALREADY_VERIFIED)
    if intent in ACCOUNT_INTENTS and state.account is None:
        return _to(state, Node.VERIFY_ACCOUNT)
    return _to(state, Node.RETRIEVE_POLICY)


def _other(state: AgentState) -> AgentState:
    """Small talk, or what the classifier filed as small talk. A question waiting for an answer is asked again
    instead of dropped, and a real question is looked up rather than met with "anything else?" (log D61)."""
    message, question = state.user_message, state.open_question
    lead = (templates.YOURE_WELCOME_LEAD if THANKS.search(message)
            else templates.NO_NEED_TO_APOLOGISE if APOLOGY.search(message) else None)
    if question is not None:
        # Asked again with no lead counts towards the loop guard; with a lead it is small talk (log D59).
        return _reply(state, f"{lead} {question}" if lead else question, asked=question, small_talk=lead is not None)
    if lead is None and state.account is not None and state.last_reply == templates.verified(state.account.name):
        return _reply(state, templates.VERIFIED_FOLLOW_UP, small_talk=True)
    if lead is None and _needs_answer(message):
        query = state.classification.search_query or message
        looked_up = state.classification.model_copy(update={"intent": "policy_question", "search_query": query})
        return _to(state, Node.RETRIEVE_POLICY, classification=looked_up)
    return _reply(state, _small_talk(state, lead), small_talk=True)


def _needs_answer(message: str) -> bool:
    """A question or a request, even without a question mark ("can you send me a cheque", "my screen goes white").
    Short replies such as "ok" or "great" stay small talk."""
    words = message.lower().split()
    return "?" in message or (bool(words) and words[0] in QUESTION_WORDS) or len(words) >= MIN_STATEMENT_WORDS


def _small_talk(state: AgentState, lead: str | None) -> str:
    """The introduction once; after that a short reply, so "thanks" does not restart the chat (log D59)."""
    if not state.history:
        return templates.GREETING
    if lead == templates.YOURE_WELCOME_LEAD:
        return templates.YOURE_WELCOME
    return f"{lead} {templates.ANYTHING_ELSE}" if lead else templates.ANYTHING_ELSE


# --- verify_account ---------------------------------------------------------

async def verify_account_node(state: AgentState, deps: Deps) -> Step:
    c = state.classification
    request = state.pending if c.intent == "provide_identity" else c
    # The lockout must stop the check itself, or a 4-digit code can be guessed in one session (log B5).
    if state.identity_failures >= MAX_IDENTITY_ATTEMPTS:
        again = state.last_reply in {templates.identity_locked(state.open_ticket_id, a) for a in (False, True)}
        return Step(_reply(state, templates.identity_locked(state.open_ticket_id, again), pending=None))
    # Either half may arrive alone, in any order: keep it until the other half comes (log F23).
    # An address the classifier missed is read from the message; one with a typo ("maya@example,com") is questioned.
    # Only what the customer actually wrote counts: the classifier has completed "dev@example" to dev@example.com
    # and reported "42" as the last 4 digits (log F26).
    message = state.user_message.lower()
    said = c.email if c.email and ("@" not in message or c.email.lower() in message) else None
    written = EMAIL.search(state.user_message)
    email = said or (written.group() if written else None) or state.last_email
    last4 = c.last4 if c.last4 and len(c.last4) == 4 and c.last4.isdigit() else state.pending_last4
    typo = not said and written is None and "@" in state.user_message
    if (c.email and "@" not in c.email) or typo:
        return Step(_reply(state, templates.EMAIL_INVALID, pending=request, pending_last4=last4,
                           asked=templates.EMAIL_INVALID))
    if not last4 and c.intent == "provide_identity" and _wrong_length_digits(state.user_message):
        return Step(_reply(state, templates.DIGITS_WRONG_LENGTH, pending=request, last_email=email,
                           asked=templates.DIGITS_WRONG_LENGTH))
    if not (email and last4):
        text = templates.ASK_LAST4 if email else templates.ASK_EMAIL if last4 else templates.ASK_IDENTITY
        return Step(_reply(state, text, pending=request, last_email=email, pending_last4=last4, asked=text))

    email_key = email.strip().lower()
    if deps.email_failures.check(email_key) is not None:  # log P16: checked before the tool, so no guess is tested
        return Step(_reply(state, templates.EMAIL_LOCKED, pending=None, pending_last4=None))
    # Only emails of real accounts count, so a typo is not mistaken for someone working through a list (D38).
    state = _note_tried(state, email_key)

    call = await _tool(deps, "verify_account", verify_account, {"email": email, "last4": last4})
    state = replace(state.logged(call.log_entry), last_email=email, pending_last4=None)
    if call.error is not None:
        return Step(_escalate(state, "tool_failure"), call.events)
    if not call.result.ok:
        deps.email_failures.add(email_key)
        failures = state.identity_failures + 1
        if failures >= MAX_IDENTITY_ATTEMPTS:
            return Step(_escalate(state, "identity_not_verified", identity_failures=failures, pending=None), call.events)
        text = templates.identity_not_verified(MAX_IDENTITY_ATTEMPTS - failures)
        return Step(_reply(state, text, identity_failures=failures, pending=request, asked=text), call.events)

    account = find_account(call.result.data["user_id"])
    new_device = _is_new_device(deps, account.user_id, state.client_ip)
    if state.client_ip:
        deps.known_devices.add(account.user_id, state.client_ip)
    state = replace(state, account=account, identity_failures=0, pending=None, verified_turn=state.turn,
                    new_device=new_device)
    if request is None or request.intent == "provide_identity":
        return Step(_reply(state, templates.verified(account.name)), call.events)
    return Step(_to(state, Node.RETRIEVE_POLICY, classification=request), call.events)


def _wrong_length_digits(message: str) -> bool:
    """Card digits that are not 4 long ("ends in 42"). Digits inside an email address do not count."""
    runs = re.findall(r"\d+", EMAIL.sub(" ", message))
    return bool(runs) and all(len(r) != 4 for r in runs)


def _is_new_device(deps: Deps, user_id: str, client_ip: str | None) -> bool:
    """An IP the account never verified from. With no history there is nothing to compare, so no signal."""
    known = deps.known_devices.seen(user_id)
    return client_ip is not None and bool(known) and client_ip not in known


# --- retrieve_policy --------------------------------------------------------

def _chunk(row: dict[str, Any]) -> Chunk:
    return Chunk(**{**row, "tiers": tuple(row["tiers"])})


async def retrieve_policy_node(state: AgentState, deps: Deps) -> Step:
    query = state.classification.search_query or state.user_message
    tier = state.account.tier if state.account else None
    call = await _tool(deps, "retrieve_policy", retrieve_policy,
                       {"retriever": deps.retriever, "query": query, "tier": tier})
    state = state.logged(call.log_entry)
    if call.error is not None:
        return Step(_escalate(state, "tool_failure"), call.events)

    state = replace(state, chunks=tuple(_chunk(row) for row in call.result.data["chunks"]))
    gate = retrieval_gate(list(state.chunks), deps.settings.rag_min_similarity, deps.settings.rag_min_chunks)
    if not gate.passed:
        # A plain question gets one chance to be put another way before it becomes a ticket (log D61).
        if state.intent not in ACCOUNT_INTENTS and state.last_reply != templates.REPHRASE:
            return Step(_reply(state, templates.REPHRASE), call.events)
        return Step(_escalate(state, gate.reason), call.events)
    nxt = Node.DECIDE_ACTION if state.intent in ACCOUNT_INTENTS else Node.RESPOND
    return Step(_to(state, nxt), call.events)


# --- decide_action ----------------------------------------------------------

def match_charge(ref: str | None, charges: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Charges arrive newest first. No reference means the latest charge."""
    if not charges:
        return None
    if not ref:
        return charges[0]
    r = ref.strip().lower()
    # billed_at too: ask_amount shows the date, and the classifier copies it back as the reference (log F24).
    exact = next((c for c in charges
                  if r in (c["charge_id"].lower(), c["invoice_id"].lower(), c["invoice_period"], c.get("billed_at"))), None)
    if exact is not None:
        return exact
    if any(word in r for word in ("this month", "latest", "current", "recent")):
        return charges[0]
    if any(word in r for word in ("last month", "previous")):
        return charges[1] if len(charges) > 1 else charges[0]
    word = MONTH_WORD.search(r)
    if word is None:
        return None
    month = next(num for name, num in MONTHS.items() if name.startswith(word.group(1)[:3]))
    return next((c for c in charges if c["invoice_period"].endswith(f"-{month}")), None)


async def decide_action(state: AgentState, deps: Deps) -> Step:
    if state.intent == "refund_status":
        return await _refund_status(state, deps)
    if not state.account.can_take_actions:
        return Step(_escalate(state, "contract_not_active"))

    call = await _tool(deps, "lookup_charges", lookup_charges, {
        "user_id": state.account.user_id, "records": deps.records, "ledger": deps.ledger, "today": deps.today()})
    state = state.logged(call.log_entry)
    if call.error is not None:
        return Step(_escalate(state, "tool_failure"), call.events)
    charges = call.result.data["charges"]
    state = state.with_fact("charges", charges)
    nxt = _billing_dispute(state, charges) if state.intent == "billing_dispute" else _refund_request(state, charges)
    return Step(nxt, call.events)


def _billing_dispute(state: AgentState, charges: list[dict[str, Any]]) -> AgentState:
    duplicate = next((c for c in charges if c["is_duplicate"]), None)
    if duplicate is not None:
        return _escalate(state, "duplicate_charge", target_charge_id=duplicate["charge_id"])
    late = next((c for c in charges if c["billed_after_cancellation"]), None)
    if late is not None:
        return _escalate(state, "billed_after_cancellation", target_charge_id=late["charge_id"])
    if state.dispute_count >= MAX_DISPUTES:
        return _escalate(state, "charge_dispute_unresolved")
    return _to(state, Node.RESPOND, last_was_refusal=True)


def _refund_request(state: AgentState, charges: list[dict[str, Any]]) -> AgentState:
    c = state.classification
    focused = next((ch for ch in charges if ch["charge_id"] == state.focus_charge_id), None)
    target = focused if not c.charge_ref and focused is not None else match_charge(c.charge_ref, charges)
    if target is None:
        misses = state.charge_misses + 1
        if state.dispute_count >= MAX_DISPUTES or misses >= MAX_CHARGE_MISSES:
            return _escalate(state, "charge_dispute_unresolved", charge_misses=0)
        text = templates.charge_not_found(charges, again=misses > 1)
        return _reply(state, text, last_was_refusal=True, charge_misses=misses, asked=text)
    state = replace(state, focus_charge_id=target["charge_id"], target_charge_id=target["charge_id"], charge_misses=0)
    if not _clear_amount(c.amount_usd, state.user_message):
        # Asking for an amount the window guard would refuse anyway only stalls the customer (live sweep, S4.3).
        if not target["in_refund_window"]:
            return _escalate(state, "outside_refund_window")
        return _reply(state, templates.ask_amount(target), asked=templates.ask_amount(target))
    return _to(state, Node.FILE_REFUND_REQUEST)


def _clear_amount(amount_usd: float | None, message: str) -> bool:
    """A refund amount the customer clearly asked for. The classifier drops a minus sign (log L35), and an
    amount under a cent rounds to $0.00, which the policy check rejects as a tool error (log L36)."""
    if amount_usd is None or round(amount_usd, 2) < MIN_REFUND_USD:
        return False
    return NEGATIVE_AMOUNT.search(message) is None


def business_days_between(start: date, end: date) -> int:
    days, current = 0, start
    while current < end:
        current += timedelta(days=1)
        days += current.weekday() < 5
    return days


async def _refund_status(state: AgentState, deps: Deps) -> Step:
    call = await _tool(deps, "get_refund_status", get_refund_status,
                       {"user_id": state.account.user_id, "ledger": deps.ledger})
    state = state.logged(call.log_entry)
    if call.error is not None:
        return Step(_escalate(state, "tool_failure"), call.events)
    refunds = call.result.data["refunds"]
    state = state.with_fact("refunds", refunds)
    # "Am I getting my money?" while a refund request waits for a person: the ledger is still read (M1), but the
    # answer is the ticket's status in fixed words, not a model answer that might promise or open a ticket (D61).
    waiting = state.mode == "awaiting_human" and state.open_ticket_intent == "refund_request"
    if not refunds:
        if waiting:
            return Step(_ticket_status(state, deps, refund=True, last_was_refusal=False), call.events)
        return Step(_reply(state, templates.NO_REFUND_YET, last_was_refusal=True), call.events)

    latest = refunds[0]
    waited = business_days_between(date.fromisoformat(latest["created_at"]), deps.today())
    state = replace(state.with_fact("business_days_since_latest_refund", waited), target_charge_id=latest["charge_id"])
    if latest["status"] == "failed":
        return Step(_escalate(state, "refund_failed"), call.events)
    overdue = latest["status"] == "succeeded" and waited > SETTLEMENT_BUSINESS_DAYS and state.dispute_count >= 1
    if overdue or state.dispute_count >= MAX_DISPUTES:
        return Step(_escalate(state, "refund_not_received"), call.events)
    if waiting:
        return Step(_ticket_status(state, deps, refund=True), call.events)
    return Step(_to(state, Node.RESPOND, last_was_refusal=True), call.events)


# --- file_refund_request ------------------------------------------------

def hide_card_numbers(message: str) -> tuple[str, bool]:
    """A full card number (13 to 19 digits, spaces or dashes allowed) becomes "card ending 1234" before the
    classifier, the chat history or the transcript sees it (log F25). The last 4 stay so verification works."""
    hidden = CARD_NUMBER.sub(lambda m: "card ending " + NON_DIGIT.sub("", m.group())[-4:], message)
    return hidden, hidden != message


def mask_contact(message: str) -> str:
    """Email and any run of 4+ digits masked, for text human agents read through the handoff API (log F6)."""
    return DIGIT_RUN.sub("****", EMAIL.sub("[email]", message)).strip()


def refund_reason(message: str) -> str:
    """The customer's own words for the human reviewer, with email and card digits masked (log F6)."""
    masked = mask_contact(message)
    if len(masked) < REFUND_REASON_MIN_CHARS:
        return "Customer confirmed the refund request"
    return masked[:REFUND_REASON_MAX_CHARS]


def risk_signals(state: AgentState) -> dict[str, bool]:
    fast = state.verified_turn is not None and state.turn - state.verified_turn <= FAST_REFUND_TURNS
    return {"several_accounts_tried": len(state.accounts_tried) >= 2, "new_device": state.new_device,
            "refund_right_after_verify": fast, "pressure_language": state.classification.pressure}


async def _notify(state: AgentState, deps: Deps, kind: str, reference: str,
                  amount_usd: float) -> tuple[AgentState, tuple[Event, ...]]:
    """Tells the email on file. A failed notice shows in the drawer and the reviewer's log, but never changes
    the customer's reply or marks the step failed: the refund itself is unaffected (same rule as B1)."""
    call = await _tool(deps, "notify_account_holder", notify_account_holder, {
        "user_id": state.account.user_id, "kind": kind, "amount_usd": amount_usd,
        "invoice_id": _invoice_id(state, state.target_charge_id), "reference": reference,
        "outbox": deps.outbox, "today": deps.today(),
    })
    return state.logged(call.log_entry), tuple(e for e in call.events if not isinstance(e, ErrorEvent))


async def file_refund_request_node(state: AgentState, deps: Deps) -> Step:
    """Checks the request against policy and files it for a human agent. Writes no refund (log D40)."""
    check = await _tool(deps, "assess_risk", assess_risk, risk_signals(state))
    risk = check.result.data
    state = state.logged(check.log_entry).with_fact("risk", risk)
    if risk["hold"]:
        return Step(_escalate(state, "risk_review"), check.events)

    call = await _tool(deps, "check_refund_policy", check_refund_policy, {
        "user_id": state.account.user_id, "charge_id": state.target_charge_id,
        "amount_usd": round(state.classification.amount_usd, 2),
        "records": deps.records, "ledger": deps.ledger, "today": deps.today(),
    })
    state = state.logged(call.log_entry)
    events = (*check.events, *call.events)
    if call.error is not None:
        return Step(_escalate(state, "tool_failure"), events)
    data = call.result.data
    if not call.result.ok:  # no one could grant it (more than was paid), so explain rather than file
        return Step(_to(state.with_fact("refund_declined", data), Node.RESPOND, last_was_refusal=True), events)
    triage = {**data, "customer_reason": refund_reason(state.user_message)}
    reason = "refund_request" if data["rule"] is None else RULE_REASONS.get(data["rule"], data["rule"])
    return Step(_escalate(state.with_fact("triage", triage), reason), events)


def _invoice_id(state: AgentState, charge_id: str) -> str:
    """Customers know invoice numbers, not internal charge ids."""
    charges = state.facts.get("charges", ())
    return next((c["invoice_id"] for c in charges if c["charge_id"] == charge_id), charge_id)


# --- escalate ---------------------------------------------------------------

BRIEFING_REPLIES = 3  # the AI's last replies the person sees before answering, so they do not contradict them
# What each tool did, in the words a support agent uses. Ticket and notice tools are the handoff itself, so omitted.
CHECK_LABELS = {
    "verify_account": "Checked identity", "retrieve_policy": "Searched the help articles",
    "lookup_charges": "Looked up charges", "get_refund_status": "Looked up refund status",
    "assess_risk": "Checked impostor signals", "check_refund_policy": "Checked the refund rules",
}


def _identity_line(state: AgentState) -> str:
    a = state.account
    if a is not None:
        return f"Verified as {a.name} ({a.tier} plan, contract {a.contract_status})"
    tries = state.identity_failures
    return f"Not verified: {tries} failed {'try' if tries == 1 else 'tries'}" if tries else "Not verified"


def _checked(state: AgentState) -> list[str]:
    """This turn's tool calls as plain lines; the refund check names its verdict and the rule it hit."""
    lines = []
    for entry in state.tool_log:
        name, _, outcome = entry.partition(": ")
        label = CHECK_LABELS.get(name)
        if label is None:
            continue
        triage = state.facts.get("triage")
        if name == "check_refund_policy" and triage is not None:
            rule = f" ({triage['rule']})" if triage.get("rule") else ""
            lines.append(f"{label}: {triage['verdict'].replace('_', ' ')}{rule}")
        else:
            lines.append(label if outcome == "ok" else f"{label}: {outcome.replace('_', ' ')}")
    return lines


def _briefing(state: AgentState, reason: str, deps: Deps) -> dict[str, Any]:
    """What the person reads first (log D69): the problem, why now, who, what was checked, what the AI already said
    and earlier tickets from this chat. Built from state and the transcript; email and long digit runs masked."""
    transcript = deps.transcripts.get(state.session_id)
    entries = transcript.entries if transcript else ()
    told = [mask_contact(e.text) for e in entries if e.role == "assistant"][-BRIEFING_REPLIES:]
    earlier = [{"ticket_id": t.ticket_id, "summary": t.summary, "status": t.status}
               for t in sorted(deps.tickets.all(), key=lambda t: t.created_at)
               if t.packet.get("session_id") == state.session_id]
    return {
        "problem": mask_contact(_problem(state, deps)),
        "latest": mask_contact(state.user_message),
        "why_now": templates.TICKET_SUMMARIES.get(reason, reason),
        "identity": _identity_line(state),
        "checked": _checked(state),
        "customer_was_told": told,
        "customer_messages": sum(e.role == "customer" for e in entries),
        "pushback": state.dispute_count,
        "earlier_tickets": earlier,
        "mood": (f"Frustrated in {state.frustrated_turns} message{'' if state.frustrated_turns == 1 else 's'}"
                 if state.frustrated_turns else None),
        "conduct": _conduct(state.abuse_count) if state.abuse_count else None,
    }


def build_packet(state: AgentState, reason: str, deps: Deps) -> dict[str, Any]:
    """Handoff packet built from state, so nothing in it is model-written."""
    a, c = state.account, state.classification
    customer = ({"user_id": a.user_id, "tier": a.tier, "contract_status": a.contract_status, "verified": True}
                if a else {"verified": False})
    return {
        "reason": reason,
        "customer": customer,
        "claim": {"message": state.user_message, "amount_usd": c.amount_usd if c else None,
                  "charge_ref": c.charge_ref if c else None},
        "charge_id": state.target_charge_id,
        "triage": state.facts.get("triage"),
        "records_checked": {k: v for k, v in state.facts.items() if k != "triage"},
        "agent_actions": list(state.tool_log),
        "policies_cited": [ch.chunk_id for ch in state.chunks],
        "policy_versions": {ch.chunk_id: ch.version for ch in state.chunks},  # the exact text read (log D71)
        "dispute_count": state.dispute_count,
        "session_id": state.session_id,
        "briefing": _briefing(state, reason, deps),
    }


def _problem(state: AgentState, deps: Deps) -> str:
    """The customer's first line in this chat: the problem, not "get me someone" (P17)."""
    transcript = deps.transcripts.get(state.session_id)
    first = next((e.text for e in transcript.entries if e.role == "customer"), None) if transcript else None
    return first or state.user_message


def _topic_doc(state: AgentState) -> str | None:
    """The policy doc closest to the question, so an unanswered technical question goes to Technical."""
    return max(state.chunks, key=lambda c: c.similarity).doc if state.chunks else None


async def escalate_node(state: AgentState, deps: Deps) -> Step:
    reason = state.escalation_reason or "max_steps"
    account = state.account
    tier = account.tier if account else None
    priority = ticket_priority(reason, tier, frustrated=state.frustrated_turns > 0)
    team = ticket_team(reason, _topic_doc(state))
    owner = account.user_id if account else state.session_id
    call = await _tool(deps, "create_ticket", create_ticket, {
        "store": deps.tickets, "user_id": account.user_id if account else None,
        "summary": f"{templates.TICKET_SUMMARIES.get(reason, reason)}: {mask_contact(_problem(state, deps))[:200]}",
        "reason": reason, "priority": priority, "team": team,
        "issue_key": f"{owner}:{reason}:{state.target_charge_id or ''}",
        "packet": build_packet(state, reason, deps), "now": deps.now(),
    })
    state = state.logged(call.log_entry)
    if call.error is not None:
        return Step(_reply(state, templates.TICKET_FAILED), call.events)

    ticket = call.result.data
    triage = state.facts.get("triage")
    if triage is not None:  # same words whatever the policy check said: the AI never hints at the outcome
        text = templates.refund_request_filed(triage["amount_usd"], _invoice_id(state, triage["charge_id"]),
                                              ticket["ticket_id"], ticket["existing"])
    elif reason == "abusive_customer":
        text = templates.abuse_ended(ticket["ticket_id"])
    else:
        text = templates.escalated(reason, ticket["ticket_id"], team, ticket["existing"])
    events = (*call.events, EscalationEvent(reason=reason, ticket_id=ticket["ticket_id"], priority=priority))
    notice = "refund_held" if reason == "risk_review" else "request_filed" if triage is not None else None
    if notice is not None and not ticket["existing"]:  # the real account holder hears about every request
        amount = triage["amount_usd"] if triage else round(state.classification.amount_usd or 0.0, 2)
        state, sent = await _notify(state, deps, notice, ticket["ticket_id"], amount)
        events = (*events, *sent)
    return Step(_reply(state, text, mode="awaiting_human", open_ticket_id=ticket["ticket_id"], dispute_count=0,
                       last_was_refusal=False, open_ticket_intent=state.intent, asked=None, frustrated_turns=0,
                       status_asks=state.status_asks if ticket["ticket_id"] == state.open_ticket_id else 0,
                       customer_waiting=state.customer_waiting and ticket["ticket_id"] == state.open_ticket_id,
                       ai_stopped=state.ai_stopped or reason == "abusive_customer"),
                events)


# --- respond ----------------------------------------------------------------

def token_events(text: str) -> tuple[TokenEvent, ...]:
    words = text.split(" ")
    groups = [" ".join(words[i:i + TOKEN_CHUNK_WORDS]) for i in range(0, len(words), TOKEN_CHUNK_WORDS)]
    return tuple(TokenEvent(text=g + (" " if i < len(groups) - 1 else "")) for i, g in enumerate(groups))


async def _grounded_answer(state: AgentState,
                           deps: Deps) -> tuple[str | None, str, tuple[Usage, ...], tuple[str, ...]]:
    """Buffer the whole answer, check citations, promises, identity asks (log D75) and tone (log D79), regenerate once. Nothing unchecked reaches
    the customer.

    Returns the answer (None if both drafts failed a gate), the last gate's reason, every call's usage, and one
    reason per draft a check sent back or trimmed, for monitoring (log D90)."""
    a = state.account
    account = {"name": a.name, "tier": a.tier, "contract_status": a.contract_status} if a else None
    excerpts = "\n".join(f"[{c.chunk_id}] {c.heading}: {c.text}" for c in state.chunks)
    facts = {k: v for k, v in state.facts.items() if k not in REVIEWER_ONLY_FACTS}
    upset = state.frustrated_turns if state.classification and state.classification.frustrated else 0
    given = templates.answer_prompt(state.user_message, recent_turns(state), account, facts, excerpts, upset=upset)
    prompt = pii.mask(given)
    usage: tuple[Usage, ...] = ()
    blocks: tuple[str, ...] = ()
    reason = "uncited_answer"
    for _ in range(2):
        reply = await deps.llm.generate(templates.RESPOND_SYSTEM, prompt.text)
        usage = (*usage, reply.usage)
        answer = normalize_citations(pii.restore(reply.value, prompt.values))
        grounded = grounding_gate(answer, list(state.chunks))
        gate = grounded if not grounded.passed else promise_gate(answer)
        gate = identity_ask_gate(answer) if gate.passed else gate
        gate = tone_gate(answer) if gate.passed else gate
        gate = detail_gate(answer, given) if gate.passed else gate  # nothing the model was not given (log D85)
        if gate.passed:
            trimmed = drop_invented_ack(answer, state.user_message)
            blocks = (*blocks, "invented_ack") if trimmed != answer else blocks
            answer = trimmed
            if deps.checker is not None and upset:  # an upset customer: the tone verdict is awaited (log D89)
                blocked, used = await checker.tone_check(deps.checker, state.session_id, prompt.text,
                                                         pii.mask(answer, prompt.values).text,
                                                         deps.settings.tone_review_timeout_s)
                usage = (*usage, used) if used else usage
                if not blocked:
                    return answer, "ok", usage, blocks
                reason, blocks = "unprofessional_answer", (*blocks, "tone_review")
                continue
            if deps.checker is not None:  # records a verdict only; never waits or changes the answer (log D86)
                checker.shadow(deps.checker, state.session_id, prompt.text, pii.mask(answer, prompt.values).text)
            return answer, "ok", usage, blocks
        reason = gate.reason if grounded.passed else "uncited_answer"
        blocks = (*blocks, reason)
    return None, reason, usage, blocks


# Replies that may repeat without meaning the customer is stuck: small talk, and "try again later" errors.
REPEATABLE_REPLIES = frozenset({templates.GREETING, templates.YOURE_WELCOME, templates.ANYTHING_ELSE,
                                templates.OUT_OF_SCOPE, templates.MODEL_UNAVAILABLE, templates.TICKET_FAILED})


def _guard_repeat(state: AgentState) -> AgentState:
    """The same fixed question twice in a row gets a way out; the third time goes to a person (log D59).
    Only while the AI has the chat: with a ticket open, the person is already the way out."""
    reply = state.reply
    if state.small_talk:  # "sorry", "thanks" or a phone question: never a loop, and the question stays open (D61)
        return state
    if state.mode != "bot" or reply in REPEATABLE_REPLIES:
        return replace(state, last_reply=reply, reply_repeats=1)
    repeats = state.reply_repeats + 1 if reply == state.last_reply else 1
    if repeats >= MAX_REPLY_REPEATS:
        return _escalate(state, "stuck_in_loop", reply=None, last_reply=None, reply_repeats=0, asked=None)
    nudged = f"{reply} {templates.REPEAT_NUDGE}" if repeats > 1 else reply
    return replace(state, reply=nudged, last_reply=reply, reply_repeats=repeats)


# Fixed replies the model may reword to fit the conversation (log D67). Locks, the linked-account reply and the
# PIN explainer stay word for word: their exact wording is a security decision (D38, D59, D61).
REWORDABLE_REPLIES = frozenset({
    templates.ASK_IDENTITY, templates.ASK_LAST4, templates.ASK_EMAIL, templates.EMAIL_INVALID,
    templates.DIGITS_WRONG_LENGTH, templates.GREETING, templates.YOURE_WELCOME, templates.ANYTHING_ELSE,
    *(templates.identity_not_verified(n) for n in range(1, MAX_IDENTITY_ATTEMPTS)),
})


async def _reworded(state: AgentState, deps: Deps, fixed: str) -> tuple[str, tuple[Usage, ...]]:
    """The fixed reply in the model's words if the gate accepts them, else the fixed reply itself."""
    if not deps.settings.reword_fixed_replies or fixed not in REWORDABLE_REPLIES:
        return fixed, ()
    core = fixed.removesuffix(f" {templates.IDENTITY_OPTIONS}")
    kept = fixed[len(core):]  # sent word for word after the rewording
    prompt = pii.mask(templates.reword_prompt(core, state.user_message, recent_turns(state)))
    try:
        reply = await deps.llm.generate(templates.REWORD_SYSTEM, prompt.text)
    except LLMError:  # a busy model costs nothing here: the fixed text is a complete reply
        return fixed, ()
    reworded = pii.restore(reply.value, prompt.values).strip()
    return (f"{reworded}{kept}" if reword_gate(core, reworded).passed else fixed), (reply.usage,)


def _abuse(state: AgentState, deps: Deps) -> AgentState:
    """Abuse aimed at the assistant or staff is not frustration (log D82): it never hands a person the abuse
    unasked. The first time a calm boundary; then the AI stops and the team decides whether to reply."""
    count = state.abuse_count + 1
    if count < ABUSE_LIMIT:
        return _reply(state, templates.ABUSE_BOUNDARY, abuse_count=count)
    if state.mode == "awaiting_human" and _note_conduct(deps, state.open_ticket_id, count):
        return _reply(state, templates.abuse_ended(state.open_ticket_id), abuse_count=count, ai_stopped=True)
    return _escalate(state, "abusive_customer", abuse_count=count)


def _conduct(count: int) -> str:
    return f"Abusive in {count} message{'' if count == 1 else 's'}"


def _note_conduct(deps: Deps, ticket_id: str | None, count: int) -> bool:
    """Tag the open ticket so the team sees it; False if there is none to tag."""
    return _note_on_ticket(deps, ticket_id, "conduct", _conduct(count))


def _note_on_ticket(deps: Deps, ticket_id: str | None, key: str, note: str) -> bool:
    """Write one briefing line on the open ticket; False if there is none."""
    ticket = deps.tickets.get(ticket_id) if ticket_id else None
    if ticket is None or ticket.status != "open":
        return False
    briefing = {**ticket.packet.get("briefing", {}), key: note}
    deps.tickets.save(replace(ticket, packet=MappingProxyType({**ticket.packet, "briefing": briefing})))
    return True


def _calmed(state: AgentState, text: str) -> str:
    """A frustrated message hears one calm line first, in new words if they push again, never a second apology
    (log D80). How it is said only: code has already decided what happens."""
    c = state.classification
    if c is None or not c.frustrated or state.ai_stopped or "sorry" in text.lower():
        return text
    return f"{templates.CALM_AGAIN if state.calmed else templates.CALM_FIRST} {text}"


def _with_card_notice(state: AgentState, text: str) -> str:
    """A full card number was hidden before anything read it: tell the customer why (log F25)."""
    return f"{templates.CARD_NUMBER_HIDDEN} {text}" if state.card_number_hidden else text


async def respond(state: AgentState, deps: Deps) -> Step:
    if state.reply is not None:
        state = _guard_repeat(state)
        if state.node == Node.ESCALATE:
            return Step(state)
        worded, usage = await _reworded(state, deps, state.reply)
        text = _with_card_notice(state, _calmed(state, worded))
        question = (state.asked or state.open_question) if state.small_talk else state.asked
        calmed = state.calmed or text != _with_card_notice(state, worded)
        return Step(_to(state, Node.END, reply=text, open_question=question, calmed=calmed), token_events(text),
                    usage=usage)
    text, reason, usage, blocks = await _grounded_answer(state, deps)
    if text is None and state.intent in ACCOUNT_INTENTS:  # a money question: say who decides, no ticket (log D65)
        text = _with_card_notice(state, templates.REFUND_DECIDED_BY_PERSON)
        return Step(_to(state, Node.END, reply=text, open_question=templates.REFUND_DECIDED_BY_PERSON),
                    token_events(text), usage=usage, gate_blocks=blocks)
    if text is None:
        return Step(_escalate(state, reason), usage=usage, gate_blocks=blocks)
    calm = _calmed(state, text)  # the model's own acknowledgement counts; a dropped one gets the calm line (D84)
    calmed = state.calmed or calm != text
    text = _with_card_notice(state, calm)
    return Step(_to(state, Node.END, reply=text, last_reply=None, reply_repeats=0, open_question=None,
                    cited=_cited(text, state.chunks), calmed=calmed), token_events(text), usage, blocks)


def _cited(answer: str, chunks: tuple[Chunk, ...]) -> tuple[tuple[str, str], ...]:
    """Each chunk the answer cites, once, with the version of its text (log D71)."""
    versions = {c.chunk_id: c.version for c in chunks}
    ids = dict.fromkeys(cid for cid in CITATION.findall(answer) if cid in versions)
    return tuple((cid, versions[cid]) for cid in ids)
