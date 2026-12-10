"""Tool: tell the account holder about a refund on their account (log D39).

The address always comes from the account record, so whoever is in the chat cannot choose where
the notice goes. If an impostor got through, the real customer still finds out within minutes.
"""

import uuid
from datetime import date

from app.tools.accounts import find_account
from app.tools.base import ToolError, ToolResult
from app.tools.stores import Notice, NoticeKind, Outbox

NOT_YOU = ("If this wasn't you, reply to this email straight away and we will stop it and secure your account. "
           "No refund can be sent anywhere except the card that was charged.")


def _message(kind: NoticeKind, amount_usd: float, invoice_id: str, reference: str,
             note: str | None) -> tuple[str, str]:
    if kind == "request_filed":
        return ("We received a refund request on your account",
                f"A refund request of ${amount_usd:.2f} for invoice {invoice_id} was filed with our Billing team "
                f"under ticket {reference}. A member of the team will review it. {NOT_YOU}")
    if kind == "refund_held":
        return ("A refund request on your account is on hold",
                f"Someone asked for a refund of ${amount_usd:.2f} for invoice {invoice_id}. It is on hold while our "
                f"team reviews it under ticket {reference}. {NOT_YOU}")
    if kind == "refund_approved":
        return ("Your refund was approved",
                f"Our team approved a refund of ${amount_usd:.2f} for invoice {invoice_id} to your original card "
                f"(reference {reference}). Card refunds typically appear within 5 to 10 business days. {NOT_YOU}")
    return ("An update on your refund request",
            f"Our team reviewed your refund request for invoice {invoice_id} and could not approve it. "
            f"Their note: {note or 'none'}. You can reply to this email to ask for another review.")


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


def notify_account_holder(user_id: str, kind: NoticeKind, amount_usd: float, invoice_id: str, reference: str,
                          outbox: Outbox, today: date, note: str | None = None) -> ToolResult:
    account = find_account(user_id)
    if account is None:
        raise ToolError(f"Unknown user_id: {user_id}", retryable=False)
    subject, body = _message(kind, amount_usd, invoice_id, reference, note)
    notice = Notice(notice_id=f"nt_{uuid.uuid4().hex[:10]}", user_id=user_id, to=account.email, kind=kind,
                    subject=subject, body=body, created_at=today)
    outbox.add(notice)
    return ToolResult(ok=True, data={"notice_id": notice.notice_id, "to": mask_email(account.email), "kind": kind,
                                     "subject": subject})
