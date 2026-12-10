"""Tools the orchestrator may trigger, by name. Voice reaches them only through a chat turn (log D29).

No tool here moves money (log D40). `decide_refund` and `resolve_ticket` are for human agents through
the handoff API, so no model, prompt or voice call can reach them.
"""

from collections.abc import Callable
from types import MappingProxyType
from typing import Any

from app.tools.accounts import verify_account
from app.tools.actions import check_refund_policy, create_ticket
from app.tools.billing import get_refund_status, lookup_charges
from app.tools.notifications import notify_account_holder
from app.tools.policies import retrieve_policy

MODEL_TOOLS: MappingProxyType[str, Callable[..., Any]] = MappingProxyType({
    "verify_account": verify_account,
    "lookup_charges": lookup_charges,
    "get_refund_status": get_refund_status,
    "retrieve_policy": retrieve_policy,
    "check_refund_policy": check_refund_policy,
    "create_ticket": create_ticket,
    "notify_account_holder": notify_account_holder,
})
