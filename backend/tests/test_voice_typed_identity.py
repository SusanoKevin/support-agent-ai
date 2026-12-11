"""Voice collects identity by typing (log D76, narrows L51). Audio cannot be masked before Gemini Live hears it, so
when the chat agent asks for identity, `done` says so and the voice assistant asks the customer to type the details
in the chat box, where they are masked like any chat message (D72)."""

from app.agent import templates
from app.events import DoneEvent
from tests.test_orchestrator import MAYA, C, make_deps, turn


def done(events) -> DoneEvent:
    return next(e for e in events if isinstance(e, DoneEvent))


async def test_an_identity_ask_marks_done_for_typing():
    deps = make_deps(C("refund_request", amount_usd=30))
    assert done(await turn(deps, message="I want $30 back")).type_identity is True


async def test_other_replies_do_not():
    deps = make_deps(C("policy_question"), C("refund_request", amount_usd=30, **MAYA))
    assert done(await turn(deps, message="how do refunds work?")).type_identity is False
    assert done(await turn(deps)).type_identity is False


def test_the_voice_prompt_never_asks_for_details_aloud():
    prompt = templates.VOICE_SYSTEM_PROMPT
    assert "Never ask the customer to say an email address or card digits aloud" in prompt
    assert "type them in the chat box" in prompt
