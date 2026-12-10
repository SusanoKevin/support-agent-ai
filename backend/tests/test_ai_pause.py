"""The support team can pause the AI: new chats go straight to a person with no model call (P21)."""

from dataclasses import replace

from app.agent import templates
from tests.test_api_agent import SID, _app, _call, _chat, desk
from tests.test_orchestrator import C
from tests.test_takeover import SilentLLM

LEAD = desk("Priya")


async def test_pausing_the_ai_is_kept_per_company():
    app, _ = _app()
    assert (await _call(app, "POST", "/api/agent/settings", headers=LEAD, json={"ai_paused": True})).json() == {"ai_paused": True}
    assert (await _call(app, "GET", "/api/agent/settings", headers=LEAD)).json() == {"ai_paused": True}
    other = desk("Priya", workspace="visitor-b1")
    assert (await _call(app, "GET", "/api/agent/settings", headers=other)).json() == {"ai_paused": False}


async def test_while_paused_chats_go_to_a_person_without_the_model():
    app, deps = _app()
    await _call(app, "POST", "/api/agent/settings", headers=LEAD, json={"ai_paused": True})
    app.state.deps = replace(app.state.deps, llm=SilentLLM([]))   # fails the test if the model is called
    first = await _chat(app, "Where is my invoice?")
    esc = next(data for name, data in first if name == "escalation")
    assert esc["reason"] == "ai_paused"
    text = "".join(d["text"] for n, d in first if n == "token")
    assert text.startswith(templates.ESCALATION_LEAD["ai_paused"])
    again = await _chat(app, "Hello?")
    assert "".join(d["text"] for n, d in again if n == "token") == templates.awaiting_human(esc["ticket_id"])


async def test_resuming_hands_new_chats_back_to_the_ai():
    app, _ = _app(C("other"))
    await _call(app, "POST", "/api/agent/settings", headers=LEAD, json={"ai_paused": True})
    await _call(app, "POST", "/api/agent/settings", headers=LEAD, json={"ai_paused": False})
    events = await _chat(app, "Where is my invoice?")
    assert not any(name == "escalation" for name, _ in events)  # the AI answers again
    assert any(name == "token" for name, _ in events)
