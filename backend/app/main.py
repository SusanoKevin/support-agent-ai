"""FastAPI entrypoint. `/api/chat` streams agent turns (chat and voice both use it, log D29); `/api/voice/token`
mints Live tokens; `/api/agent/*` is the token-checked handoff API a helpdesk, CRM or ITSM tool calls (log D41)."""

import asyncio
import logging
import math
import secrets
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.agent import console
from app.agent.deps import Deps
from app.agent.chain import ChainLLM, NimLLM
from app.agent.checker import NimChecker
from app.agent.llm import LLM, GeminiLLM
from app.agent.metrics import REPORT_DAYS, Feedback, PgMetrics, StatusReport, build_report
from app.agent.orchestrator import run_turn
from app.agent.alerts import build_alerts
from app.agent.sessions import InMemorySessionStore
from app.config import Settings, get_settings
from app.db import make_pool
from app.events import DoneEvent, ErrorEvent
from app.help import find_article, load_help
from app.rag.embeddings import GeminiEmbedder
from app.rag.retriever import PgVectorRetriever
from app.expiry import SessionLocks
from app.ratelimit import SlidingWindowLimiter
from app.tools.billing import DEMO_ANCHOR, load_billing, shift_dates
from app.tools.stores import DemoWorkspaces, InMemoryRefundLedger, InMemoryTicketStore
from app.voice import GeminiVoiceTokenIssuer, VoiceTokenError, VoiceTokenIssuer

logger = logging.getLogger("support_agent")


# Matches ID_PATTERN in frontend/lib/session.ts.
SessionId = Annotated[str, Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


class ChatRequest(BaseModel):
    session_id: SessionId
    message: str = Field(min_length=1, max_length=2000)
    # Browser-held id for this visitor's copy of the demo data (review H1). Defaults to the session.
    workspace_id: SessionId | None = None


class VoiceTokenRequest(BaseModel):
    session_id: SessionId


class TakeoverRequest(BaseModel):
    force: bool = False  # take the chat from the colleague who has it, announced to the customer (P18)


class HumanMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class DecisionRequest(BaseModel):
    decision: Literal["approve", "deny", "resolve"]
    amount_usd: float | None = Field(default=None, gt=0, le=100_000)
    # Shown to the customer in chat and in the email, so the human agent writes it for them.
    note: str = Field(min_length=1, max_length=1000)
    # For finance and the audit trail; never shown to the customer (log D46).
    internal_note: str = Field(default="", max_length=1000)


class FeedbackRequest(BaseModel):
    resolved: bool  # "Did this solve it?" yes or no (log D68)
    workspace_id: SessionId | None = None


class SettingsRequest(BaseModel):
    ai_paused: bool


class VoiceTokenResponse(BaseModel):
    token: str
    model: str
    expires_at: str
    new_session_expires_at: str


MINUTE_S = 60
HOUR_S = 60 * 60
DAY_S = 24 * HOUR_S
ALL_VISITORS = "all"
UPDATES_PER_MINUTE = 90  # the widget polls every 2 s while a person is involved (30 a minute)
STATUS_PER_MINUTE = 30  # the status page refreshes once a minute; this leaves room for reloads
UPDATES_PER_IP_PER_MINUTE = 240  # a few open tabs; a new session id per call must not get round the cap (log D100)
HANDOFF_PER_MINUTE = 120
# Letters, spaces and .'- : the name is shown to the customer and may be rendered by a helpdesk (log D103).
AGENT_NAME_PATTERN = r"^\p{L}[\p{L}\p{M} .'-]*$"
HISTORY_PER_MINUTE = 30  # read once when the widget opens; this leaves room for reloads and tabs
STATUS_CACHE_S = 30  # one database read per 30 s however many people have the page open
FEEDBACK_PER_MINUTE = 10  # a person changing their mind a few times, not a script


def client_ip(request: Request, trusted_header: str) -> str:
    """The socket address, unless a proxy that overwrites `trusted_header` is in front (see config)."""
    if trusted_header:
        forwarded = request.headers.get(trusted_header, "").strip()
        if forwarded:
            return forwarded
    return request.client.host if request.client else "unknown"


def _too_many(wait_s: float, what: str) -> HTTPException:
    seconds = max(1, math.ceil(wait_s))
    return HTTPException(429, {"message": f"Too many {what}. Please wait {seconds} seconds and try again.",
                               "retryable": True}, headers={"Retry-After": str(seconds)})


def _daily_limit_reached() -> HTTPException:
    return HTTPException(429, {"message": "The demo has reached today's limit. Please try again tomorrow.",
                               "retryable": False})


def _voice_issuer(settings: Settings) -> VoiceTokenIssuer | None:
    if not (settings.gemini_api_key and settings.gemini_live_model):
        logger.warning("Voice disabled: GEMINI_API_KEY or GEMINI_LIVE_MODEL is empty")
        return None
    return GeminiVoiceTokenIssuer(settings.gemini_api_key, settings.gemini_live_model,
                                  settings.voice_token_ttl_min, settings.voice_new_session_window_s)


# With a fast backup there is no point letting Gemini hang for the full limit (log D66, L50).
PRIMARY_TIMEOUT_WITH_BACKUP_S = 10.0


def build_llm(settings: Settings) -> LLM:
    """Gemini alone, or Gemini then NVIDIA NIM when an NVIDIA key is set (log D66)."""
    has_backup = bool(settings.nvidia_api_key)
    timeout_s = min(settings.llm_timeout_s, PRIMARY_TIMEOUT_WITH_BACKUP_S) if has_backup else settings.llm_timeout_s
    gemini = GeminiLLM(settings.gemini_api_key, settings.gemini_classify_model, settings.gemini_answer_model,
                       timeout_s, answer_thinking_level=settings.gemini_answer_thinking_level,
                       fallback_model=settings.gemini_fallback_model)
    if not has_backup:
        return gemini
    nim = NimLLM(settings.nvidia_api_key, settings.nim_model, settings.llm_timeout_s)
    return ChainLLM([gemini, nim], settings.backup_cooldown_s)


def build_checker(settings: Settings) -> NimChecker | None:
    """Bolt reviews answers in shadow mode when an NVIDIA key and a checker model are set (log D86)."""
    if not settings.nvidia_api_key or not settings.nim_checker_model:
        return None
    return NimChecker(NimLLM(settings.nvidia_api_key, settings.nim_checker_model, settings.llm_timeout_s))


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """The schema is not touched here: scripts/ingest.py applies it, so the server needs no admin login (log D99)."""
    settings: Settings = app.state.settings
    pool = make_pool(settings.database_url)
    await pool.open()
    records = shift_dates(load_billing(), (date.today() - DEMO_ANCHOR).days)  # see billing.DEMO_ANCHOR
    embedder = GeminiEmbedder(settings.gemini_api_key, settings.gemini_embed_model, settings.embed_dim)
    app.state.deps = Deps(
        llm=build_llm(settings),
        checker=build_checker(settings),
        retriever=PgVectorRetriever(pool, embedder),
        records=records,
        ledger=InMemoryRefundLedger(records.refunds),
        tickets=InMemoryTicketStore(),
        sessions=InMemorySessionStore(),
        settings=settings,
        voice=_voice_issuer(settings),
        workspaces=DemoWorkspaces(records.refunds),
        metrics=PgMetrics(pool),
        alerts=build_alerts(settings),
    )
    try:
        yield
    finally:
        await pool.close()


class _NoSniff:
    """`X-Content-Type-Options: nosniff` on every response (log D102). Plain ASGI, so the chat stream is not buffered."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Content-Type-Options"] = "nosniff"
            await send(message)

        await self._app(scope, receive, with_header if scope["type"] == "http" else send)


def get_deps(request: Request) -> Deps:
    return request.app.state.deps


async def _sse(req: ChatRequest, deps: Deps, lock: asyncio.Lock, ip: str) -> AsyncIterator[dict[str, str]]:
    """Every stream ends with `done`, even when something unexpected fails mid-turn.

    Turns on one session run one at a time, so a second tab or a voice call during a typed turn
    waits instead of overwriting the first turn's state (review M2, log L13).
    """
    try:
        async with lock:
            async for event in run_turn(req.session_id, req.message, deps, client_ip=ip,
                                        workspace_id=req.workspace_id or req.session_id):
                yield event.to_sse()
    except Exception:
        logger.exception("Chat turn failed for session %s", req.session_id)
        yield ErrorEvent(code="internal_error", message="Something went wrong on our side.", retryable=True).to_sse()
        yield DoneEvent(session_id=req.session_id).to_sse()


def create_app(deps: Deps | None = None, settings: Settings | None = None) -> FastAPI:
    """Pass `deps` to skip startup wiring (tests inject fakes; no database or Gemini)."""
    settings = settings or (deps.settings if deps else get_settings())
    docs = {} if settings.api_docs else {"docs_url": None, "redoc_url": None, "openapi_url": None}
    app = FastAPI(title="Customer Support Agent", lifespan=None if deps else _lifespan, **docs)
    app.state.settings = settings
    if deps is not None:
        app.state.deps = deps
    app.add_middleware(_NoSniff)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_origin],
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    chat_per_session = SlidingWindowLimiter(settings.rate_limit_per_minute, MINUTE_S)
    chat_per_ip = SlidingWindowLimiter(settings.rate_limit_ip_per_minute, MINUTE_S)
    voice_per_ip = SlidingWindowLimiter(settings.voice_tokens_per_hour, HOUR_S)
    turns_per_day = SlidingWindowLimiter(settings.global_turns_per_day, DAY_S)
    voice_per_day = SlidingWindowLimiter(settings.global_voice_tokens_per_day, DAY_S)
    lock_for = SessionLocks()  # idle locks are dropped, held ones never (log D98)

    @app.get("/health")
    async def health() -> dict[str, str]:
        """Also used to warm the free Render instance before the demo."""
        return {"status": "ok"}

    @app.post("/api/chat")
    async def chat(req: ChatRequest, request: Request, deps: Deps = Depends(get_deps)) -> EventSourceResponse:
        """Capped per session and per IP (log P1). Voice turns come through here too (D29)."""
        ip = client_ip(request, settings.client_ip_header)
        wait = chat_per_ip.check(ip) or chat_per_session.check(req.session_id)
        if wait is not None:
            logger.warning("Chat rate limit hit for session %s", req.session_id)
            raise _too_many(wait, "messages")
        if turns_per_day.hit(ALL_VISITORS) is not None:
            logger.warning("Daily chat budget used up")
            raise _daily_limit_reached()
        chat_per_ip.add(ip)
        chat_per_session.add(req.session_id)
        turn_deps = deps.for_workspace(req.workspace_id or req.session_id)
        return EventSourceResponse(_sse(req, turn_deps, lock_for(req.session_id), ip))

    @app.post("/api/voice/token", response_model=VoiceTokenResponse)
    async def voice_token(req: VoiceTokenRequest, request: Request, response: Response,
                          deps: Deps = Depends(get_deps)) -> VoiceTokenResponse:
        """Single-use, short-lived token with the model and prompt locked (app/voice.py). Never the real key."""
        if console.in_human_mode(deps, req.session_id):  # a person has the chat; the Live model must not answer
            raise HTTPException(409, {"message": "A member of our team is in this chat. Please continue in text.",
                                      "retryable": False})
        if deps.voice is None:
            raise HTTPException(503, {"message": "Voice isn't available on this server.", "retryable": False})
        ip = client_ip(request, settings.client_ip_header)
        wait = voice_per_ip.check(ip)
        if wait is not None:
            raise _too_many(wait, "voice sessions")
        if voice_per_day.hit(ALL_VISITORS) is not None:
            logger.warning("Daily voice budget used up")
            raise _daily_limit_reached()
        voice_per_ip.add(ip)
        try:
            minted = await deps.voice.mint(req.session_id)
        except VoiceTokenError:
            logger.exception("Voice token mint failed for session %s", req.session_id)
            raise HTTPException(503, {"message": "Voice couldn't start. Please try again in a moment.", "retryable": True}) from None
        response.headers["Cache-Control"] = "no-store"
        return VoiceTokenResponse(token=minted.token, model=minted.model, expires_at=minted.expires_at.isoformat(),
                                  new_session_expires_at=minted.new_session_expires_at.isoformat())

    updates_per_session = SlidingWindowLimiter(UPDATES_PER_MINUTE, MINUTE_S)
    history_per_ip = SlidingWindowLimiter(HISTORY_PER_MINUTE, MINUTE_S)
    updates_per_ip = SlidingWindowLimiter(UPDATES_PER_IP_PER_MINUTE, MINUTE_S)

    @app.get("/api/sessions/{session_id}/history")
    async def session_history(session_id: Annotated[str, Path(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
                              request: Request, deps: Deps = Depends(get_deps)) -> dict[str, Any]:
        """The chat so far, for a widget that was reloaded. The session id is the key, as for /updates (log L11)."""
        wait = history_per_ip.hit(client_ip(request, settings.client_ip_header))
        if wait is not None:
            raise _too_many(wait, "history requests")
        return console.history(deps, session_id)

    @app.get("/api/sessions/{session_id}/updates")
    async def session_updates(session_id: Annotated[str, Path(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
                              request: Request,
                              after: Annotated[int, Query(ge=0)] = 0,
                              workspace_id: Annotated[str | None, Query(min_length=8, max_length=64,
                                                                        pattern=r"^[A-Za-z0-9_-]+$")] = None,
                              deps: Deps = Depends(get_deps)) -> dict[str, Any]:
        """Human messages and decisions for the customer's widget. Knowing the session id is the only key,
        the same as for /api/chat (log L11)."""
        wait = updates_per_ip.hit(client_ip(request, settings.client_ip_header)) or updates_per_session.hit(session_id)
        if wait is not None:
            raise _too_many(wait, "update checks")
        console.hand_back_if_idle(deps, session_id)
        return console.updates(deps, session_id, after)

    @app.get("/api/help")
    async def help_index() -> dict[str, Any]:
        """The help center the AI links to (log D45). Public, read only."""
        return {"articles": [{"doc": a.doc, "title": a.title, "sections": [s.heading for s in a.sections]}
                             for a in load_help()]}

    @app.get("/api/help/{doc}")
    async def help_article(doc: Annotated[str, Path(min_length=1, max_length=40, pattern=r"^[a-z0-9_-]+$")]
                           ) -> dict[str, object]:
        article = find_article(doc)
        if article is None:
            raise HTTPException(404, {"message": "No such help article."})
        return article.as_dict()

    feedback_per_ip = SlidingWindowLimiter(FEEDBACK_PER_MINUTE, MINUTE_S)

    @app.post("/api/sessions/{session_id}/feedback")
    async def feedback(session_id: Annotated[str, Path(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
                       req: FeedbackRequest, request: Request, deps: Deps = Depends(get_deps)) -> dict[str, bool]:
        """"Did this solve it?" (log D68). Only a conversation that happened can be rated; the latest answer counts."""
        wait = feedback_per_ip.hit(client_ip(request, settings.client_ip_header))
        if wait is not None:
            raise _too_many(wait, "ratings")
        if deps.transcripts.get(session_id) is None:
            raise HTTPException(404, {"message": "No conversation to rate.", "retryable": False})
        rating = Feedback(at=deps.now(), workspace_id=req.workspace_id or session_id, session_id=session_id,
                          resolved=req.resolved)
        try:
            await deps.metrics.record_feedback(rating)
        except Exception:
            logger.exception("Could not record feedback for session %s", session_id)
            raise HTTPException(503, {"message": "We couldn't save that. Please try again.",
                                      "retryable": True}) from None
        return {"saved": True}

    status_per_ip = SlidingWindowLimiter(STATUS_PER_MINUTE, MINUTE_S)
    app.state.handoff_per_ip = SlidingWindowLimiter(HANDOFF_PER_MINUTE, MINUTE_S)
    status_cache: dict[str, tuple[float, StatusReport]] = {}

    @app.get("/api/status", response_model=StatusReport)
    async def status(request: Request, response: Response, deps: Deps = Depends(get_deps)) -> StatusReport:
        """Public, read only (log D63): totals and recent turn timings, never who was in a conversation."""
        wait = status_per_ip.hit(client_ip(request, settings.client_ip_header))
        if wait is not None:
            raise _too_many(wait, "status checks")
        cached = status_cache.get("report")
        if cached is None or time.monotonic() - cached[0] > STATUS_CACHE_S:
            now = deps.now()
            try:
                since = now - timedelta(days=REPORT_DAYS)
                rows = await deps.metrics.recent(since)
                report = build_report(rows, await deps.metrics.latest_check(), now,
                                      await deps.metrics.recent_feedback(since))
            except Exception:
                logger.exception("Status report failed")
                raise HTTPException(503, {"message": "Status is unavailable right now.", "retryable": True}) from None
            cached = (time.monotonic(), report)
            status_cache["report"] = cached
        response.headers["Cache-Control"] = f"public, max-age={STATUS_CACHE_S}"
        return cached[1]

    _register_console(app, lock_for)
    return app


@dataclass(frozen=True)
class HandoffCall:
    """The demo company and the person acting in it, from the integrating tool's headers."""

    deps: Deps
    actor: console.Actor


def handoff_call(
    request: Request,
    x_workspace_id: Annotated[str, Header(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
    x_agent_name: Annotated[str, Header(min_length=1, max_length=60, pattern=AGENT_NAME_PATTERN)],
    authorization: Annotated[str, Header()] = "",
) -> HandoffCall:
    """Every handoff route. The bearer token is the integration's shared secret (HANDOFF_API_TOKEN); with no
    token configured the API is off. The workspace id scopes the public demo to one visitor (log L11, L46).
    HANDOFF_DEMO_OPEN skips the token so the demo's support-team panel works from the browser."""
    settings = request.app.state.settings
    wait = request.app.state.handoff_per_ip.hit(client_ip(request, settings.client_ip_header))
    if wait:
        raise _too_many(wait, "support team requests")
    if not settings.handoff_demo_open:
        expected = settings.handoff_api_token
        if not expected:
            raise HTTPException(503, {"message": "The handoff API is not enabled on this server."})
        if not secrets.compare_digest(authorization.encode(), f"Bearer {expected}".encode()):
            raise HTTPException(401, {"message": "Invalid or missing handoff API token."})
    deps: Deps = request.app.state.deps
    # Reads must not create a company; pausing the AI does (console.set_ai_paused).
    return HandoffCall(deps.for_workspace(x_workspace_id, create=False), console.Actor(name=x_agent_name.strip()))


ConsoleSessionId = Annotated[str, Path(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
TicketId = Annotated[str, Path(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")]
Handoff = Annotated[HandoffCall, Depends(handoff_call)]


def _run(action: Callable[[], Any]) -> Any:
    try:
        return action()
    except console.ConsoleError as exc:
        raise HTTPException(exc.status, {"reason": exc.reason, **exc.data}) from None


def _register_console(app: FastAPI, lock_for: Callable[[str], asyncio.Lock]) -> None:
    """The handoff API for the support team's tool (log D41). Changes to a chat take that chat's turn lock, so a decision or
    a takeover never overwrites a turn that is running."""

    @app.get("/api/agent/tickets")
    async def agent_tickets(call: Handoff) -> dict[str, Any]:
        return {"tickets": console.list_tickets(call.deps)}

    @app.post("/api/agent/tickets/{ticket_id}/decision")
    async def agent_decision(ticket_id: TicketId, req: DecisionRequest, call: Handoff) -> dict[str, Any]:
        ticket = _run(lambda: console.locate(call.deps, ticket_id))
        async with lock_for(ticket.packet.get("session_id") or ticket_id):
            data = _run(lambda: console.decide(call.deps, call.actor, ticket_id, req.decision, req.amount_usd,
                                               req.note, req.internal_note))
        logger.info("Ticket %s: %s by %s", ticket_id, req.decision, call.actor.name)
        return data

    @app.post("/api/agent/tickets/{ticket_id}/pick-up")
    async def agent_pick_up(ticket_id: TicketId, call: Handoff) -> dict[str, Any]:
        ticket = _run(lambda: console.locate(call.deps, ticket_id))
        async with lock_for(ticket.packet.get("session_id") or ticket_id):
            return _run(lambda: console.pick_up(call.deps, call.actor, ticket_id))

    @app.get("/api/agent/conversations")
    async def agent_conversations(call: Handoff) -> dict[str, Any]:
        return {"conversations": console.list_conversations(call.deps)}

    @app.get("/api/agent/conversations/{session_id}")
    async def agent_conversation(session_id: ConsoleSessionId, call: Handoff) -> dict[str, Any]:
        return _run(lambda: console.conversation(call.deps, session_id))

    @app.post("/api/agent/conversations/{session_id}/takeover")
    async def agent_takeover(session_id: ConsoleSessionId, req: TakeoverRequest, call: Handoff) -> dict[str, Any]:
        async with lock_for(session_id):
            state = _run(lambda: console.take_over(call.deps, call.actor, session_id, req.force))
        return {"mode": state.mode, "human_agent": state.human_agent}

    @app.post("/api/agent/conversations/{session_id}/messages")
    async def agent_message(session_id: ConsoleSessionId, req: HumanMessageRequest, call: Handoff) -> dict[str, Any]:
        async with lock_for(session_id):
            state = _run(lambda: console.send_message(call.deps, call.actor, session_id, req.text))
        return {"mode": state.mode}

    @app.post("/api/agent/conversations/{session_id}/release")
    async def agent_release(session_id: ConsoleSessionId, call: Handoff) -> dict[str, Any]:
        async with lock_for(session_id):
            state = _run(lambda: console.release(call.deps, session_id))
        return {"mode": state.mode}

    @app.get("/api/agent/settings")
    async def agent_settings(call: Handoff) -> dict[str, Any]:
        return console.settings(call.deps)

    @app.post("/api/agent/settings")
    async def agent_set_settings(req: SettingsRequest, call: Handoff) -> dict[str, Any]:
        return console.set_ai_paused(call.deps, req.ai_paused)


app = create_app()
