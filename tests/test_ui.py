"""Textual UI tests (headless, no network): draft preservation, scrolling, history."""

from __future__ import annotations

import time
import uuid

import pytest

from wire.profile import Profile
from wire.store import Message, Store
from wire.ui import Transcript, WireApp


def incoming(body: str) -> Message:
    return Message(uuid.uuid4().hex, "in", time.time(), "text", body=body, status="received")


@pytest.fixture
def app(paired):
    return WireApp(Profile("arjun").load().get_contact("mira"), connect=False)


async def test_incoming_message_keeps_draft_cursor_and_focus(app):
    async with app.run_test(size=(100, 24)) as pilot:
        draft = app.query_one("#draft")
        await pilot.press(*"I was halfway through typing", "left", "left", "left")
        before = (draft.value, draft.cursor_position)
        assert before == ("I was halfway through typing", 25)

        app.client.store.add(m := incoming("surprise!"))
        app.on_wire_event("message", m)
        await pilot.pause()

        assert (draft.value, draft.cursor_position) == before
        assert app.focused is draft
        assert any("surprise!" in w.render().plain for w in app.query(".line"))
        await pilot.press("X")   # typing continues at the same cursor spot
        assert draft.value == "I was halfway through typXing"


async def test_enter_sends_and_clears(app):
    async with app.run_test(size=(100, 24)) as pilot:
        await pilot.press(*"hello", "enter")
        out = [m for m in app.store.recent() if m.direction == "out"]
        assert [m.body for m in out] == ["hello"]
        assert out[0].status == "pending"          # offline: kept on this device
        assert app.query_one("#draft").value == ""


async def test_new_message_indicator_when_scrolled_up(app):
    async with app.run_test(size=(100, 20)) as pilot:
        for i in range(60):
            app.on_wire_event("message", incoming(f"old {i}"))
        await pilot.pause()
        transcript = app.query_one(Transcript)
        assert transcript.at_bottom                 # followed new messages so far

        transcript.scroll_home(animate=False)
        await pilot.pause()
        app.on_wire_event("message", incoming("brand new"))
        await pilot.pause()
        badge = app.query_one("#newmsg")
        assert badge.has_class("visible")
        assert transcript.scroll_y == 0             # did not yank you down

        transcript.scroll_end(animate=False)
        await pilot.pause()
        assert not badge.has_class("visible")       # back at bottom: auto-scroll resumes
        app.on_wire_event("message", incoming("follow me"))
        await pilot.pause()
        await pilot.pause()
        assert transcript.at_bottom


async def test_up_down_scroll_transcript_when_focused(app):
    async with app.run_test(size=(100, 20)) as pilot:
        for i in range(60):
            app.on_wire_event("message", incoming(f"line {i}"))
        await pilot.pause()
        transcript = app.query_one(Transcript)
        transcript.focus()
        await pilot.pause()
        start = transcript.scroll_y
        await pilot.press("up", "up", "up")
        await pilot.pause()
        assert transcript.scroll_y < start
        await pilot.press("down")
        await pilot.pause()
        assert transcript.scroll_y > start - 3


async def test_history_loads_on_start(paired):
    contact = Profile("arjun").load().get_contact("mira")
    store = Store(contact.db_path)
    store.add(incoming("from last week"))
    store.close()
    app = WireApp(Profile("arjun").load().get_contact("mira"), connect=False)
    async with app.run_test(size=(100, 24)) as pilot:
        await pilot.pause()
        assert any("from last week" in w.render().plain for w in app.query(".line"))


async def test_commands_help_and_bad_photo(app):
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press(*"/help", "enter")
        await pilot.press(*"/photo C:/no such folder/my pic.jpg", "enter")
        await pilot.pause()
        text = "\n".join(w.render().plain for w in app.query(".line"))
        assert "/photo <path>" in text
        assert "file not found" in text and "my pic.jpg" in text
