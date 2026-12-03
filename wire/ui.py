"""The Textual chat screen.

    ┌ mira  ● online   relay: connected   key: unverified ─┐  header
    │ 22:58  mira  hey!                                     │
    │ 22:59  you   hi :) ✓                                  │  transcript
    ├ ↓ 1 new message                                       ┤  (only when scrolled up)
    │ > draft…                                              │  input
    └ Enter send · Tab focus · ↑↓ scroll · /photo · /help   ┘  key guide

Incoming messages are *mounted into the transcript only*. The Input widget is
never touched, so your draft, cursor position and focus stay exactly as they were.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Input, Static

from .client import WireClient
from .photos import PhotoError, human_size
from .profile import Contact
from .store import Message, Store

BG, PANEL = "#0b0d0e", "#15181a"
MINT, LAVENDER, TEXT = "#7ee8c7", "#b9a7ff", "#ece9e4"
DIM, AMBER, RED = "#6b7075", "#e6c07b", "#ff7b7b"

GUIDE = "Enter send · Tab switch focus · ↑/↓ scroll transcript · /photo <path> · /verify · /help · /quit"

HELP = """Commands:
  /photo <path>     send a JPEG or PNG (max 5 MB); spaces in the path are fine
  /open             open the most recent photo in your image viewer
  /verify           show fingerprints and the safety number to compare
  /verify confirm   mark the contact as verified after comparing
  /help             show this list
  /quit             exit (Ctrl+Q also works)"""

OUT_STATUS = {"pending": " · pending", "sending": " · sending…",
              "delivered": " ✓", "failed": " · failed"}


class Transcript(VerticalScroll):
    """Scrollable message list. Focusable, so ↑/↓/PgUp/PgDn/Home/End scroll it."""

    @property
    def at_bottom(self) -> bool:
        return self.scroll_y >= self.max_scroll_y - 1


class WireApp(App):
    TITLE = "wire"
    CSS = f"""
    Screen {{ background: {BG}; color: {TEXT}; }}
    #header {{ height: 1; background: {PANEL}; padding: 0 1; }}
    Transcript {{ height: 1fr; padding: 0 1; background: {BG};
                  scrollbar-size-vertical: 1; scrollbar-background: {BG}; scrollbar-color: #2a2f33; }}
    Transcript:focus {{ background: #0e1112; }}
    .line {{ width: 1fr; }}
    #newmsg {{ height: 1; display: none; background: {MINT}; color: {BG}; text-align: center; }}
    #newmsg.visible {{ display: block; }}
    #draft {{ height: 1; border: none; padding: 0 1; background: {PANEL}; color: {TEXT}; }}
    #draft:focus {{ border: none; }}
    #guide {{ height: 1; padding: 0 1; color: {DIM}; background: {BG}; }}
    """

    def __init__(self, contact: Contact, connect: bool = True):
        super().__init__()
        self.profile = contact
        self.store = Store(contact.db_path)
        self.client = WireClient(contact, self.store, self.on_wire_event)
        self.connect = connect
        self.lines: dict[str, Static] = {}   # message id -> widget, to update status
        self.unread = 0
        self.name_width = max(3, len(contact.contact_name))

    # ------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        yield Static(id="header")
        yield Transcript(id="transcript")
        yield Static(id="newmsg")
        yield Input(placeholder=f"Message {self.profile.contact_name}", id="draft")
        yield Static(GUIDE, id="guide")

    def on_mount(self) -> None:
        transcript = self.query_one(Transcript)
        for m in self.store.recent():
            widget = Static(self.format_message(m), classes="line")
            self.lines[m.id] = widget
            transcript.mount(widget)
        transcript.scroll_end(animate=False)
        self.watch(transcript, "scroll_y", self.on_transcript_scrolled)
        self.refresh_header()
        self.query_one("#draft", Input).focus()
        if self.connect:
            self.run_worker(self.client.run(), exclusive=True)

    def on_unmount(self) -> None:
        self.store.close()

    # ------------------------------------------------------- rendering
    def format_message(self, m: Message) -> Text:
        line = Text()
        line.append(time.strftime("%H:%M", time.localtime(m.ts)) + "  ", style=DIM)
        if m.direction == "out":
            line.append("you".ljust(self.name_width), style=f"bold {LAVENDER}")
        else:
            line.append(self.profile.contact_name.ljust(self.name_width), style=f"bold {MINT}")
        line.append("  ")
        if m.kind == "text":
            line.append(m.body, style=TEXT)
        else:
            line.append(f"[photo] {m.filename} · {human_size(m.size)}", style=TEXT)
            if m.direction == "in":
                line.append(f" · received → {m.path}", style=DIM)
            else:
                photo_status = {"pending": "queued", "sending": "sending…"}.get(m.status, m.status)
                line.append(f" · {photo_status}", style=MINT if m.status == "delivered" else DIM)
                return line
        if m.direction == "out":
            line.append(OUT_STATUS.get(m.status, ""), style=MINT if m.status == "delivered" else DIM)
        return line

    def refresh_header(self) -> None:
        c = self.client
        h = Text()
        h.append(self.profile.contact_name, style=f"bold {MINT}")
        h.append("  ● online" if c.peer_online else "  ○ offline",
                 style=MINT if c.peer_online else DIM)
        relay_style = {"connected": DIM, "rejected": RED}.get(c.relay_state, AMBER)
        relay_text = {"offline": "reconnecting…"}.get(c.relay_state, c.relay_state)
        h.append(f"   relay: {relay_text}", style=relay_style)
        key_text, key_style = {
            "unknown": ("waiting for key", DIM),
            "unverified": ("unverified", AMBER),
            "verified": ("verified ✓", MINT),
            "changed": ("KEY CHANGED: sending paused", f"bold {RED}"),
        }[c.key_state]
        h.append(f"   key: {key_text}", style=key_style)
        self.query_one("#header", Static).update(h)

    def add_line(self, content: Text, message_id: str | None = None, follow: bool = False) -> None:
        """Append a line to the transcript without touching the input box."""
        transcript = self.query_one(Transcript)
        was_at_bottom = transcript.at_bottom
        widget = Static(content, classes="line")
        if message_id:
            self.lines[message_id] = widget
        transcript.mount(widget)
        if was_at_bottom or follow:
            transcript.scroll_end(animate=False)
        else:
            self.unread += 1
            badge = self.query_one("#newmsg", Static)
            badge.update(f"↓ {self.unread} new message{'s' if self.unread > 1 else ''} (scroll down)")
            badge.add_class("visible")

    def on_transcript_scrolled(self, _value: float) -> None:
        if self.unread and self.query_one(Transcript).at_bottom:
            self.unread = 0
            self.query_one("#newmsg", Static).remove_class("visible")

    def notice(self, text: str) -> None:
        self.add_line(Text(text, style=f"italic {AMBER}"), follow=True)

    # ----------------------------------------------- events from the client
    def on_wire_event(self, kind: str, data: object) -> None:
        if kind == "status":
            self.refresh_header()
        elif kind == "message":
            m: Message = data
            self.add_line(self.format_message(m), m.id, follow=(m.direction == "out"))
        elif kind == "updated":
            m = data
            if m and m.id in self.lines:
                self.lines[m.id].update(self.format_message(m))
        elif kind == "notice":
            self.notice(str(data))

    # ------------------------------------------------------------ input
    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.clear()
        if not text:
            return
        if text.startswith("/"):
            self.handle_command(text)
            return
        self.client.send_text(text)
        if self.client.key_state == "changed":
            self.notice("Queued. Sending is paused until you re-verify (/verify).")

    def handle_command(self, text: str) -> None:
        command, _, arg = text.partition(" ")
        command = command.lower()
        if command in ("/quit", "/exit"):
            self.exit()
        elif command == "/help":
            self.notice(HELP)
        elif command == "/photo":
            try:
                self.client.send_photo(arg)
            except PhotoError as e:
                self.notice(f"Photo not sent: {e}")
        elif command == "/verify":
            if arg.strip().lower() == "confirm":
                self.notice(self.client.confirm_verification())
            else:
                self.notice(self.client.verification_text())
        elif command == "/open":
            self.open_latest_photo()
        else:
            self.notice(f"Unknown command {command}. Type /help.")

    def open_latest_photo(self) -> None:
        photos = [m for m in self.store.recent() if m.kind == "photo"]
        if not photos:
            self.notice("No photos yet.")
            return
        path = photos[-1].path
        if sys.platform.startswith("win"):
            os.startfile(path)  # noqa: S606 - opens with the default viewer
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
        self.notice(f"Opened {path}")
