"""Contact details out of every model call (log D72). Emails and phone numbers become numbered placeholders before a
prompt leaves the server, and code puts the real values back in what the model returns. The classifier copies a
placeholder into its `email` field, so identity checks keep working without the model seeing the address.

Card numbers are hidden earlier, before anything stores the message (nodes.hide_card_numbers, log F25). The last 4
digits, amounts, dates and invoice ids stay: the agent needs them and none identifies a person on its own.
Voice goes browser to Gemini directly and is not covered (log L51).
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# 10 to 15 digits with the usual separators: phone numbers, not dates (8 digits) or the last 4 of a card.
PHONE = re.compile(r"(?<![\w$])\+?\(?\d(?:[\s().-]*\d){9,14}(?!\w)")
PLACEHOLDER = re.compile(r"\[?((?:email|phone)_\d+)\]?")


@dataclass(frozen=True)
class Masked:
    text: str
    values: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))  # placeholder -> original


def mask(text: str, values: Mapping[str, str] | None = None) -> Masked:
    """Replace emails and phone numbers. Pass the `values` of earlier text so the same address keeps its number."""
    known = dict(values or {})

    def placeholder(kind: str, original: str) -> str:
        existing = next((p for p, v in known.items() if v == original), None)
        if existing is not None:
            return existing
        count = sum(p.startswith(f"[{kind}_") for p in known) + 1
        new = f"[{kind}_{count}]"
        known[new] = original
        return new

    hidden = EMAIL.sub(lambda m: placeholder("email", m.group()), text)
    hidden = PHONE.sub(lambda m: placeholder("phone", m.group()), hidden)
    return Masked(hidden, MappingProxyType(known))


def restore(text: str, values: Mapping[str, str]) -> str:
    """Real values back in place of placeholders, with or without the brackets the model may have dropped."""
    return PLACEHOLDER.sub(lambda m: values.get(f"[{m.group(1)}]", m.group(0)), text)


# A standalone run of exactly 4 digits: a card's last 4. Not part of an amount ($1450), a date (2026-11), an id or a
# longer number.
CARD_LAST4 = re.compile(r"(?<![\w$.,/-])\d{4}(?![\w/-]|[.,]\d)")
HIDDEN_DIGITS = "••••"


def _hide_email(match: re.Match[str]) -> str:
    local, domain = match.group().split("@", 1)
    return f"{local[0]}•••@{domain}"


def for_display(text: str, hide_digits: bool) -> str:
    """Text shown again from the transcript to whoever holds the session id (log D96): emails keep their first
    letter and domain so the customer still recognises them; card digits go when `hide_digits` is set."""
    shown = EMAIL.sub(_hide_email, text)
    return CARD_LAST4.sub(HIDDEN_DIGITS, shown) if hide_digits else shown
