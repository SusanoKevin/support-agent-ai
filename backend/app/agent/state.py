"""Agent state carried across turns, and the nodes of the state machine.

State is frozen. Every node returns a new state with `dataclasses.replace`.
"""

from dataclasses import dataclass, field, replace
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal, Mapping

from app.agent.llm import Classification, Intent
from app.rag.retriever import Chunk
from app.tools.accounts import Account

# awaiting_human: a ticket is open. human: a human agent has taken over the chat and the AI stays silent (log D41).
Mode = Literal["bot", "awaiting_human", "human"]

# Intents that need a verified account, and the subset that can move money.
ACCOUNT_INTENTS: frozenset[Intent] = frozenset({"refund_request", "billing_dispute", "refund_status"})
ACTION_INTENTS: frozenset[Intent] = frozenset({"refund_request", "billing_dispute"})

MAX_DISPUTES = 2           # customer pushes back this many times after a refusal -> human
MAX_CHARGE_MISSES = 3      # charge references in a row that match nothing -> human
MAX_REPLY_REPEATS = 3      # the same fixed question this many times in a row -> human (log D59)
MAX_IDENTITY_ATTEMPTS = 3  # failed verifications before escalating
FRUSTRATION_LIMIT = 2      # frustrated messages before a person takes over unasked (log D70)
ABUSE_LIMIT = 2            # abusive messages: the first gets a boundary, this many ends the AI's part (log D82)
EMAIL_FAILURE_LIMIT = 5    # failed verifications per email, across sessions (log P16)
EMAIL_FAILURE_WINDOW_S = 15 * 60
HISTORY_TURNS = 6          # turns kept for prompts


class Node(StrEnum):
    CLASSIFY_INTENT = "classify_intent"
    VERIFY_ACCOUNT = "verify_account"
    RETRIEVE_POLICY = "retrieve_policy"
    DECIDE_ACTION = "decide_action"
    FILE_REFUND_REQUEST = "file_refund_request"
    ESCALATE = "escalate"
    RESPOND = "respond"
    END = "end"


# Shown to the customer under each reply, so everyday words only (log D61).
STATUS_LABELS: dict[Node, str] = {
    Node.CLASSIFY_INTENT: "Reading your message...",
    Node.VERIFY_ACCOUNT: "Checking your account...",
    Node.RETRIEVE_POLICY: "Looking that up...",
    Node.DECIDE_ACTION: "Checking your charges...",
    Node.FILE_REFUND_REQUEST: "Filing your request...",
    Node.ESCALATE: "Passing this to our team...",
    Node.RESPOND: "Writing a reply...",
}


def _empty() -> Mapping[str, Any]:
    return MappingProxyType({})


@dataclass(frozen=True)
class AgentState:
    session_id: str
    turn: int = 0
    history: tuple[tuple[str, str], ...] = ()  # (role, text)

    # Carried across turns
    account: Account | None = None
    identity_failures: int = 0
    last_email: str | None = None           # reused when a retry gives only new digits, or the digits come next
    pending_last4: str | None = None        # digits sent before the email, kept until it arrives (log F23)
    pending: Classification | None = None      # request waiting for identity
    dispute_count: int = 0
    last_was_refusal: bool = False
    mode: Mode = "bot"
    open_ticket_id: str | None = None
    status_asks: int = 0  # times the customer chased the open ticket (log D74)
    customer_waiting: bool = False  # chased three times: a person was alerted and can take over (log D77)
    abuse_count: int = 0  # abusive messages this session (log D82)
    ai_stopped: bool = False  # ended for abuse: no model call until a person hands the chat back (log D82)
    calmed: bool = False  # a calm line was already said, so the next one uses new words (log D80)
    open_ticket_intent: Intent | None = None  # what the open ticket is about; a new issue gets its own (log D60)
    charge_misses: int = 0                  # charge references in a row that matched nothing
    last_reply: str | None = None           # last fixed reply, and how many times in a row it went out (log D59)
    reply_repeats: int = 0
    open_question: str | None = None        # a question still waiting for an answer, repeated after small talk (log D61)
    human_agent: str | None = None          # name of the human agent who took over, shown to the customer
    focus_charge_id: str | None = None      # charge under discussion, kept when a follow-up names none
    frustrated_turns: int = 0               # messages the classifier labelled frustrated since the last ticket (D70)
    # Impostor signals (log D38)
    accounts_tried: tuple[str, ...] = ()    # user_ids of real accounts this session tried to verify as
    verified_turn: int | None = None
    new_device: bool = False                # verified from an IP the account had not verified from before

    # Reset every turn
    user_message: str = ""
    client_ip: str | None = None
    card_number_hidden: bool = False        # the message had a full card number, masked before anything read it
    asked: str | None = None                # the question this turn asks, if any; becomes open_question
    small_talk: bool = False                # this reply is small talk: it keeps the open question and is never a loop
    classification: Classification | None = None
    chunks: tuple[Chunk, ...] = ()
    facts: Mapping[str, Any] = field(default_factory=_empty)
    tool_log: tuple[str, ...] = ()
    target_charge_id: str | None = None
    escalation_reason: str | None = None
    reply: str | None = None
    cited: tuple[tuple[str, str], ...] = ()  # (chunk id, version) the answer cited, kept with the reply (log D71)
    steps_taken: int = 0
    node: Node = Node.CLASSIFY_INTENT

    @property
    def intent(self) -> Intent | None:
        return self.classification.intent if self.classification else None

    def with_fact(self, key: str, value: Any) -> "AgentState":
        return replace(self, facts=MappingProxyType({**self.facts, key: value}))

    def logged(self, entry: str) -> "AgentState":
        return replace(self, tool_log=(*self.tool_log, entry))


def start_turn(state: AgentState, message: str, client_ip: str | None = None,
               card_number_hidden: bool = False) -> AgentState:
    return replace(
        state, turn=state.turn + 1, user_message=message, client_ip=client_ip,
        card_number_hidden=card_number_hidden, asked=None, small_talk=False, classification=None, chunks=(),
        facts=_empty(),
        tool_log=(), target_charge_id=None, escalation_reason=None, reply=None, cited=(), steps_taken=0,
        node=Node.CLASSIFY_INTENT,
    )


def finish_turn(state: AgentState, reply: str) -> AgentState:
    history = (*state.history, ("customer", state.user_message), ("assistant", reply))
    return replace(state, history=history[-2 * HISTORY_TURNS:], node=Node.END)


def recent_turns(state: AgentState) -> str:
    return "\n".join(f"{role}: {text}" for role, text in state.history)
