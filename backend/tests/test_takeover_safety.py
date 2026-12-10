"""A chat has one person at a time, and a chat nobody is answering goes back to the AI (P18)."""

from dataclasses import replace
from datetime import timedelta

from tests.test_api_agent import SID, _app, _call, _chat, desk
from tests.test_orchestrator import C

ALEX, JORDAN = desk("Alex"), desk("Jordan")


async def _take(app, headers, force=False):
    return await _call(app, "POST", f"/api/agent/conversations/{SID}/takeover", headers=headers, json={"force": force})


async def test_a_second_agent_is_told_who_is_already_in_the_chat():
    app, _ = _app(C("wants_human"))
    await _chat(app, "a person please")
    assert (await _take(app, ALEX)).status_code == 200
    second = await _take(app, JORDAN)
    assert second.status_code == 409 and second.json()["detail"] == {"reason": "taken_by", "human_agent": "Alex"}


async def test_taking_a_chat_from_a_colleague_is_explicit_and_announced():
    app, _ = _app(C("wants_human"))
    await _chat(app, "a person please")
    await _take(app, ALEX)
    assert (await _take(app, JORDAN, force=True)).json()["human_agent"] == "Jordan"
    entries = (await _call(app, "GET", f"/api/sessions/{SID}/updates?after=0")).json()["entries"]
    assert entries[-1]["text"] == "Jordan from our support team has joined the chat."
    alex = await _call(app, "POST", f"/api/agent/conversations/{SID}/messages", headers=ALEX, json={"text": "still here"})
    assert alex.status_code == 409 and alex.json()["detail"]["reason"] == "taken_by"


async def test_a_chat_with_no_agent_reply_for_ten_minutes_goes_back_to_the_ai():
    app, deps = _app(C("wants_human"))
    await _chat(app, "a person please")
    await _take(app, ALEX)
    later = deps.now() + timedelta(minutes=11)
    app.state.deps = replace(app.state.deps, now=lambda: later)
    update = (await _call(app, "GET", f"/api/sessions/{SID}/updates?after=0")).json()
    assert update["mode"] != "human"
    assert "back with the support assistant" in update["entries"][-1]["text"]


async def test_an_agent_who_is_replying_keeps_the_chat():
    app, deps = _app(C("wants_human"))
    await _chat(app, "a person please")
    await _take(app, ALEX)
    soon = deps.now() + timedelta(minutes=8)
    app.state.deps = replace(app.state.deps, now=lambda: soon)
    await _call(app, "POST", f"/api/agent/conversations/{SID}/messages", headers=ALEX, json={"text": "checking"})
    later = soon + timedelta(minutes=8)
    app.state.deps = replace(app.state.deps, now=lambda: later)
    assert (await _call(app, "GET", f"/api/sessions/{SID}/updates?after=0")).json()["mode"] == "human"
