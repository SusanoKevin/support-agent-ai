"""The third chase tells a person the customer is waiting (log D77). The ticket is not changed: the chat gets a
"customer waiting" flag in the handoff API, an alert goes to HANDOFF_WEBHOOK_URL when one is set, and a person can
take over. Taking over clears the flag."""

import dataclasses
import hashlib
import hmac
import json

import httpx

from app.agent import console, templates
from app.agent.alerts import (
    SIGNATURE_TOLERANCE_S, Alert, InMemoryAlerts, WebhookAlerts, build_alerts, verify_signature,
)
from app.agent.guardrails import promise_gate
from app.config import Settings
from tests.test_orchestrator import MAYA, C, escalation, make_deps, text, turn

SID = "session-0001"
REFUND = C("refund_request", amount_usd=30, **MAYA)
ALERT = Alert(kind="customer_waiting", session_id=SID, workspace_id="ws-1", ticket_id="tk_1", asks=3,
              at="2026-12-10T12:00:00+00:00")
HOOK_URL = "https://helpdesk.example/hooks/agent"


def chase():
    return C("other", asks_ticket_status=True)


def deps_with_alerts(chases: int):
    alerts = InMemoryAlerts()
    return dataclasses.replace(make_deps(REFUND, *(chase() for _ in range(chases))), alerts=alerts), alerts


async def chased(deps, times: int) -> tuple[str, str]:
    """Files the refund, chases it `times` times; returns the ticket id and the last reply."""
    ticket_id = escalation(await turn(deps)).ticket_id
    reply = ""
    for _ in range(times):
        reply = text(await turn(deps, message="any news?"))
    return ticket_id, reply


async def test_the_third_chase_alerts_a_person_and_leaves_the_ticket_alone():
    deps, alerts = deps_with_alerts(3)
    ticket_id = escalation(await turn(deps)).ticket_id
    before = deps.tickets.get(ticket_id)
    await turn(deps, message="any news?")
    await turn(deps, message="still nothing?")
    reply = text(await turn(deps, message="can you hurry it up"))
    assert reply == templates.team_alerted(ticket_id, refund=True, already=False)
    assert deps.sessions.get(SID).customer_waiting is True
    assert [(a.kind, a.session_id, a.ticket_id, a.asks) for a in alerts.sent] == [
        ("customer_waiting", SID, ticket_id, 3)]
    after = deps.tickets.get(ticket_id)
    assert (after.priority, after.status, after.team) == (before.priority, before.status, before.team)


async def test_later_chases_do_not_alert_again():
    deps, alerts = deps_with_alerts(4)
    ticket_id, last = await chased(deps, 4)
    assert last == templates.team_alerted(ticket_id, refund=True, already=True)
    assert len(alerts.sent) == 1


async def test_two_chases_do_not_alert():
    deps, alerts = deps_with_alerts(2)
    await chased(deps, 2)
    assert alerts.sent == [] and deps.sessions.get(SID).customer_waiting is False


async def test_the_handoff_api_shows_the_flag_until_someone_takes_over():
    deps, _ = deps_with_alerts(3)
    ticket_id, _ = await chased(deps, 3)
    desk = deps.for_workspace(SID)  # a turn without a workspace header uses its session id, as the API scopes it
    assert console.list_conversations(desk)[0]["customer_waiting"] is True
    assert console.conversation(desk, SID)["customer_waiting"] is True
    ticket_row = next(t for t in console.list_tickets(desk) if t["ticket_id"] == ticket_id)
    assert ticket_row["customer_waiting"] is True
    console.take_over(desk, console.Actor("Ana"), SID)
    assert console.conversation(desk, SID)["customer_waiting"] is False
    assert next(t for t in console.list_tickets(desk) if t["ticket_id"] == ticket_id)["customer_waiting"] is False
    assert "customer_waiting" not in deps.tickets.get(ticket_id).packet  # derived from the chat, never stored


async def test_a_failing_alert_never_breaks_the_chat():
    class Broken(InMemoryAlerts):
        async def send(self, alert: Alert) -> None:
            raise RuntimeError("webhook down")

    deps = dataclasses.replace(make_deps(REFUND, chase(), chase(), chase()), alerts=Broken())
    ticket_id, last = await chased(deps, 3)
    assert last == templates.team_alerted(ticket_id, refund=True, already=False)


SECRET = "whsec-test-0123456789abcdef"
NOW = 1_796_904_000  # fixed clock for the signature timestamp


def signed_hook(handler) -> WebhookAlerts:
    return WebhookAlerts(HOOK_URL, SECRET, transport=httpx.MockTransport(handler), clock=lambda: NOW)


async def test_the_webhook_posts_the_alert_without_message_text():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), json.loads(request.content)))
        return httpx.Response(204)

    await signed_hook(handler).send(ALERT)
    assert seen == [(HOOK_URL, {"kind": "customer_waiting", "session_id": SID, "workspace_id": "ws-1",
                                "ticket_id": "tk_1", "asks": 3, "at": "2026-12-10T12:00:00+00:00"})]


async def test_the_webhook_is_signed_with_hmac_over_timestamp_and_body():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204)

    await signed_hook(handler).send(ALERT)
    request = seen[0]
    header = request.headers["X-Signature"]
    expected = hmac.new(SECRET.encode(), f"{NOW}.".encode() + request.content, hashlib.sha256).hexdigest()
    assert header == f"t={NOW},v1={expected}"
    assert verify_signature(SECRET, header, request.content, now=NOW)


def test_a_receiver_rejects_a_wrong_secret_a_changed_body_or_an_old_timestamp():
    body = b'{"kind":"customer_waiting"}'
    header = f"t={NOW},v1=" + hmac.new(SECRET.encode(), f"{NOW}.".encode() + body, hashlib.sha256).hexdigest()
    assert verify_signature(SECRET, header, body, now=NOW + 60)
    assert not verify_signature("other-secret", header, body, now=NOW)
    assert not verify_signature(SECRET, header, body + b" ", now=NOW)
    assert not verify_signature(SECRET, header, body, now=NOW + SIGNATURE_TOLERANCE_S + 1)
    assert not verify_signature(SECRET, "garbage", body, now=NOW)


async def test_a_webhook_error_is_logged_not_raised():
    await signed_hook(lambda request: httpx.Response(500)).send(ALERT)


def test_the_webhook_is_on_only_with_a_url_and_a_secret():
    assert isinstance(build_alerts(Settings(_env_file=None)), InMemoryAlerts)
    unsigned = Settings(_env_file=None, handoff_webhook_url=HOOK_URL)
    assert isinstance(build_alerts(unsigned), InMemoryAlerts)  # never sent unsigned
    on = Settings(_env_file=None, handoff_webhook_url=HOOK_URL, handoff_webhook_secret=SECRET)
    assert isinstance(build_alerts(on), WebhookAlerts)


def test_the_alert_reply_states_no_time_and_promises_nothing():
    for refund in (True, False):
        for already in (True, False):
            reply = templates.team_alerted("tk_1", refund=refund, already=already)
            assert promise_gate(reply).passed, reply
            assert not any(w in reply.lower() for w in ("hour", "day", "soon", "shortly", "within", "minute"))
