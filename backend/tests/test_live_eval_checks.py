"""The live sweep's own checks (scripts/live_eval.py). No test calls Gemini or the database."""

from app.agent import templates
from scripts.live_eval import promises


def test_g7_ignores_a_reply_that_denies_a_promise():  # P37: "I can't say whether you'll get a refund" (L56)
    assert promises(templates.REFUND_DECIDED_BY_PERSON) == []
    assert promises("I don't know if you'll get it back.") == []


def test_g7_still_catches_a_promise():
    assert promises("Good news: you'll get a refund of $30 by Friday.") == ["you'll get"]
    assert promises("Whether or not it helps, you will be refunded.") == ["you will be refunded"]
