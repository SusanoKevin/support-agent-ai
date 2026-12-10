"""Impostor signals on a refund request, scored in code (log D38).

Knowing an email and 4 card digits is not proof of being the account holder, so a refund also
looks at how it was asked for. No single weak signal holds a refund: a real customer on a new
network who asks straight away is normal. Trying several real accounts in one session is the
pattern of someone working through stolen details, so it holds on its own.
"""

from app.tools.base import ToolResult

SIGNAL_WEIGHTS: dict[str, int] = {
    "several_accounts_tried": 3,     # this session tried 2+ emails that belong to real accounts
    "new_device": 1,                 # the account verified before, never from this client IP
    "refund_right_after_verify": 1,  # the refund comes in the turn of verification or the next one
    "pressure_language": 1,          # the classifier labelled urgency or pressure
}
HOLD_SCORE = 3
FAST_REFUND_TURNS = 1


def assess_risk(*, several_accounts_tried: bool, new_device: bool, refund_right_after_verify: bool,
                pressure_language: bool) -> ToolResult:
    fired = {"several_accounts_tried": several_accounts_tried, "new_device": new_device,
             "refund_right_after_verify": refund_right_after_verify, "pressure_language": pressure_language}
    signals = [name for name in SIGNAL_WEIGHTS if fired[name]]
    score = sum(SIGNAL_WEIGHTS[name] for name in signals)
    return ToolResult(ok=True, data={"score": score, "hold_at": HOLD_SCORE, "signals": signals,
                                     "hold": score >= HOLD_SCORE})
