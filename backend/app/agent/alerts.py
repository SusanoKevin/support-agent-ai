"""Alerts to the support team (log D77). The handoff API is pulled by a helpdesk; an alert pushes one event to
HANDOFF_WEBHOOK_URL so a person hears about it without polling. No message text and no account details are sent:
the receiver calls the handoff API (with its token) to read the chat.

Every request is signed (log D78), the way Stripe signs webhooks: `X-Signature: t=<unix time>,v1=<hex>`, where the
hex is HMAC-SHA256 with HANDOFF_WEBHOOK_SECRET over "<t>.<raw body>". A receiver recomputes it, compares in constant
time, and rejects a timestamp older than SIGNATURE_TOLERANCE_S so a captured request cannot be replayed later."""

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Protocol

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

WEBHOOK_TIMEOUT_S = 5.0
SIGNATURE_HEADER = "X-Signature"
SIGNATURE_TOLERANCE_S = 300


@dataclass(frozen=True)
class Alert:
    kind: str  # "customer_waiting": chased the open ticket three times; "abusive_customer": AI ended its part (D82)
    session_id: str
    workspace_id: str
    ticket_id: str | None
    asks: int  # messages behind the alert: chases, or abusive messages
    at: str  # ISO 8601


class AlertSink(Protocol):
    async def send(self, alert: Alert) -> None: ...


class InMemoryAlerts:
    """Keeps alerts; the default when no webhook is set, and what tests read."""

    def __init__(self) -> None:
        self.sent: list[Alert] = []

    async def send(self, alert: Alert) -> None:
        self.sent.append(alert)


def _digest(secret: str, timestamp: int, body: bytes) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def sign(secret: str, timestamp: int, body: bytes) -> str:
    return f"t={timestamp},v1={_digest(secret, timestamp, body)}"


def verify_signature(secret: str, header: str, body: bytes, now: float | None = None,
                     tolerance_s: int = SIGNATURE_TOLERANCE_S) -> bool:
    """What a receiver runs on the raw body. Wrong secret, changed body, bad header or an old timestamp: False."""
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        timestamp = int(parts["t"])
        given = parts["v1"]
    except (KeyError, ValueError):
        return False
    if abs((time.time() if now is None else now) - timestamp) > tolerance_s:
        return False
    return hmac.compare_digest(given.encode("utf-8", "replace"), _digest(secret, timestamp, body).encode())


class WebhookAlerts:
    """POSTs each alert as signed JSON. A failure is logged, never raised: the customer's chat must not depend on it."""

    def __init__(self, url: str, secret: str, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._url = url
        self._secret = secret
        self._transport = transport
        self._clock = clock

    async def send(self, alert: Alert) -> None:
        body = json.dumps(asdict(alert), separators=(",", ":")).encode()  # signed bytes are the bytes sent
        headers = {"Content-Type": "application/json",
                   SIGNATURE_HEADER: sign(self._secret, int(self._clock()), body)}
        try:
            async with httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT_S, transport=self._transport) as client:
                response = await client.post(self._url, content=body, headers=headers)
                response.raise_for_status()
        except httpx.HTTPError:
            logger.warning("Alert webhook failed for session %s", alert.session_id, exc_info=True)


def build_alerts(settings: Settings) -> AlertSink:
    """On only with both a URL and a secret: an unsigned alert is never sent."""
    if settings.handoff_webhook_url and settings.handoff_webhook_secret:
        return WebhookAlerts(settings.handoff_webhook_url, settings.handoff_webhook_secret)
    if settings.handoff_webhook_url:
        logger.warning("HANDOFF_WEBHOOK_URL is set without HANDOFF_WEBHOOK_SECRET; alerts are not sent")
    return InMemoryAlerts()
