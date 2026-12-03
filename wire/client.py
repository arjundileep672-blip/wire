"""The Wire client engine: talks to the relay, encrypts, stores and retries.

It knows nothing about the screen. Whoever creates it (the Textual app, or a
test) passes an `on_event(kind, data)` callback and is told about:

    "status"   relay / contact / key state changed          data=None
    "message"  a new message was stored (sent or received)  data=Message
    "updated"  a message's status changed (e.g. delivered)  data=Message
    "notice"   something the user should read               data=str

Delivery rules:
  * Every message gets a random id when it is created. Retries reuse it, and the
    receiver ignores ids it has already stored, so retries never duplicate.
  * A message is "delivered" only when the other client sends back an encrypted
    acknowledgement after saving it.
  * Undelivered messages wait on this device and are resent whenever both sides
    are online again.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import struct
import time
import uuid
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from . import crypto
from .photos import PhotoError, check_photo, read_photo, safe_filename, save_atomically
from .profile import Contact
from .relay import MAX_FRAME_BYTES
from .store import Message, Store

RETRY_AFTER_SECONDS = 10      # resend a "sending" message if no ack after this long
ID_RE = re.compile(r"^[0-9a-f]{32}$")
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")   # keep \t and \n
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def check_relay_url(url: str, insecure: bool = False) -> None:
    """Refuse unencrypted ws:// to anything but this computer, unless --insecure."""
    parsed = urlparse(url)
    if parsed.scheme not in ("ws", "wss"):
        raise ValueError(f"relay URL must start with ws:// or wss:// (got {url!r})")
    if parsed.scheme == "ws" and parsed.hostname not in LOCAL_HOSTS and not insecure:
        raise ValueError("refusing plain ws:// to a remote relay; use wss:// "
                         "(or pass --insecure if you really mean it)")


def clean_text(text: str, limit: int) -> str:
    return CONTROL_CHARS.sub("", text)[:limit]


class WireClient:
    def __init__(self, contact: Contact, store: Store,
                 on_event: Callable[[str, object], None] | None = None):
        self.profile = contact
        self.store = store
        self.on_event = on_event or (lambda kind, data: None)
        self.key = contact.private_key
        self.my_pubkey = self.key.public_key.encode().hex()

        self.ws: ClientConnection | None = None
        self.relay_state = "connecting"   # connecting | connected | offline | rejected
        self.peer_online = False
        self.changed_key: str | None = None  # new key seen after verification
        self.sent_at: dict[str, float] = {}  # message id -> last send time
        self._flush_lock = asyncio.Lock()

    # ------------------------------------------------------------------ state
    @property
    def contact_pubkey(self) -> str | None:
        return self.profile.config.get("contact_pubkey")

    @property
    def key_state(self) -> str:
        """unknown (no key yet) | unverified | verified | changed (sending paused)"""
        if self.changed_key:
            return "changed"
        if not self.contact_pubkey:
            return "unknown"
        return "verified" if self.profile.config.get("contact_verified") else "unverified"

    @property
    def can_send(self) -> bool:
        return (self.ws is not None and self.relay_state == "connected"
                and self.peer_online and self.key_state in ("verified", "unverified"))

    def emit(self, kind: str, data: object = None) -> None:
        self.on_event(kind, data)

    def notice(self, text: str) -> None:
        self.emit("notice", text)

    # ------------------------------------------------------------ connection
    async def run(self) -> None:
        """Stay connected to the relay forever, reconnecting with backoff."""
        retry_task = asyncio.create_task(self._retry_loop())
        delay = 1
        try:
            while True:
                self.relay_state = "connecting"
                self.emit("status")
                close_code = None
                try:
                    async with connect(self.profile.config["relay_url"],
                                       max_size=MAX_FRAME_BYTES, open_timeout=10,
                                       ping_interval=20, ping_timeout=20) as ws:
                        delay = 1
                        await self._session(ws)
                        close_code = ws.close_code
                except (OSError, asyncio.TimeoutError, WebSocketException):
                    pass
                self.ws = None
                self.peer_online = False
                if close_code in (4001, 4002):
                    self.relay_state = "rejected"
                    self.emit("status")
                    self.notice("The relay rejected this profile's token." if close_code == 4001
                                else "This profile was opened somewhere else; disconnected here.")
                    return
                self.relay_state = "offline"
                self.emit("status")
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10)
        finally:
            retry_task.cancel()

    async def _session(self, ws: ClientConnection) -> None:
        cfg = self.profile.config
        await ws.send(json.dumps({
            "type": "hello",
            "room": cfg["room"],
            "slot": cfg["slot"],
            "token": cfg["token"],
            "peer_hash": cfg["peer_hash"],
            "pubkey": self.my_pubkey,
        }))
        self.ws = ws
        try:
            async for raw in ws:
                frame = json.loads(raw)
                kind = frame.get("type")
                if kind == "welcome":
                    self.relay_state = "connected"
                    await self._peer_update(frame["peer_online"], frame.get("peer_pubkey"))
                elif kind == "peer":
                    await self._peer_update(frame["online"], frame.get("peer_pubkey"))
                elif kind == "msg":
                    await self._receive(frame)
                elif kind == "ack":
                    self._handle_ack(frame)
        except ConnectionClosed:
            pass

    async def _peer_update(self, online: bool, pubkey: str | None) -> None:
        self.peer_online = online
        if online and pubkey:
            self._check_key(pubkey)
        self.emit("status")
        if self.can_send:
            await self.flush(resend_all=True)

    async def _retry_loop(self) -> None:
        while True:
            await asyncio.sleep(3)
            if self.can_send:
                await self.flush()

    # ------------------------------------------------------- keys / verify
    def _check_key(self, pubkey: str) -> None:
        cfg = self.profile.config
        name = self.profile.contact_name
        stored = cfg.get("contact_pubkey")
        if stored is None:
            cfg["contact_pubkey"], cfg["contact_verified"] = pubkey, False
            self.profile.save()
            self.notice(f"Received {name}'s key (unverified). Type /verify to compare safety numbers.")
        elif pubkey == stored:
            self.changed_key = None
        elif cfg.get("contact_verified"):
            if self.changed_key != pubkey:
                self.changed_key = pubkey
                self.notice(f"WARNING: {name}'s verified key CHANGED. Sending is paused.\n"
                            f"  old: {crypto.fingerprint(stored)}\n"
                            f"  new: {crypto.fingerprint(pubkey)}\n"
                            f"Confirm with {name} out of band, then /verify and /verify confirm.")
        else:
            cfg["contact_pubkey"] = pubkey
            self.profile.save()
            self.notice(f"{name}'s key changed (it was never verified). "
                        f"New fingerprint: {crypto.fingerprint(pubkey)}")

    def verification_text(self) -> str:
        name = self.profile.contact_name
        theirs = self.changed_key or self.contact_pubkey
        if not theirs:
            return f"No key from {name} yet. They need to come online once."
        lines = [f"Your fingerprint:   {crypto.fingerprint(self.my_pubkey)}",
                 f"{name}'s fingerprint: {crypto.fingerprint(theirs)}",
                 f"Safety number:      {crypto.safety_number(self.my_pubkey, theirs)}"]
        if self.changed_key:
            lines.insert(0, f"{name}'s key changed. Old: {crypto.fingerprint(self.contact_pubkey)}")
        lines.append(f"Compare the safety number with {name} by phone or in person. "
                     "If identical, type /verify confirm.")
        return "\n".join(lines)

    def confirm_verification(self) -> str:
        cfg = self.profile.config
        if self.changed_key:
            cfg["contact_pubkey"] = self.changed_key
            self.changed_key = None
        if not cfg.get("contact_pubkey"):
            return "Nothing to verify yet."
        cfg["contact_verified"] = True
        self.profile.save()
        self.emit("status")
        asyncio.create_task(self.flush(resend_all=True))
        return f"{self.profile.contact_name} is now verified."

    # --------------------------------------------------------------- sending
    def send_text(self, body: str) -> Message:
        m = Message(id=uuid.uuid4().hex, direction="out", ts=time.time(),
                    kind="text", body=body, status="pending")
        return self._queue(m)

    def send_photo(self, path_text: str) -> Message:
        """Raises PhotoError with a user-friendly message if the file is unusable."""
        data, name = read_photo(path_text)
        ext = check_photo(data)
        mid = uuid.uuid4().hex
        # Keep our own copy so retries work even if the original file moves.
        copy = save_atomically(self.profile.photos_dir / "sent", safe_filename(mid, name, ext), data)
        m = Message(id=mid, direction="out", ts=time.time(), kind="photo",
                    filename=name, size=len(data), path=str(copy), status="pending")
        return self._queue(m)

    def _queue(self, m: Message) -> Message:
        self.store.add(m)
        self.emit("message", m)
        asyncio.create_task(self.flush())
        return m

    async def flush(self, resend_all: bool = False) -> None:
        """Send pending messages, and resend ones that were never acknowledged."""
        async with self._flush_lock:
            for m in self.store.undelivered():
                if not self.can_send:
                    return
                waited = time.time() - self.sent_at.get(m.id, 0)
                if m.status == "sending" and not resend_all and waited < RETRY_AFTER_SECONDS:
                    continue
                try:
                    frame = self._build_frame(m)
                except OSError:
                    self._set_status(m.id, "failed")
                    continue
                if m.status != "sending":
                    self._set_status(m.id, "sending")   # before send: an ack may race us
                self.sent_at[m.id] = time.time()
                try:
                    await self.ws.send(frame)
                except (ConnectionClosed, AttributeError):
                    return

    def _build_frame(self, m: Message) -> str:
        header = {"id": m.id, "kind": m.kind, "ts": m.ts}
        attachment = b""
        if m.kind == "text":
            header["body"] = m.body
        else:
            header.update(filename=m.filename, size=m.size)
            attachment = Path(m.path).read_bytes()
        header_bytes = json.dumps(header).encode()
        plaintext = struct.pack(">I", len(header_bytes)) + header_bytes + attachment
        box = crypto.encrypt(self.key, self.contact_pubkey, plaintext)
        return json.dumps({"type": "msg", "box": base64.b64encode(box).decode()})

    def _set_status(self, message_id: str, status: str) -> None:
        self.store.set_status(message_id, status)
        self.emit("updated", self.store.get(message_id))

    # ------------------------------------------------------------- receiving
    async def _receive(self, frame: dict) -> None:
        if self.key_state not in ("verified", "unverified"):
            return  # paused (key changed): no ack, so the sender keeps it pending
        try:
            plaintext = crypto.decrypt(self.key, self.contact_pubkey, base64.b64decode(frame["box"]))
            (header_len,) = struct.unpack(">I", plaintext[:4])
            header = json.loads(plaintext[4:4 + header_len])
            attachment = plaintext[4 + header_len:]
            mid = str(header["id"])
            if not ID_RE.match(mid):
                raise ValueError("bad id")
        except (crypto.CryptoError, ValueError, KeyError, struct.error, TypeError):
            self.notice("Dropped a message that could not be decrypted.")
            return

        if self.store.get(mid) is None:          # first time we see this id
            ts = float(header.get("ts", time.time()))
            if header.get("kind") == "photo":
                try:
                    ext = check_photo(attachment)
                except PhotoError as e:
                    self.notice(f"Rejected an incoming photo: {e}")
                    await self._send_ack(mid)    # stop the sender retrying forever
                    return
                name = clean_text(Path(str(header.get("filename", "photo")).replace("\\", "/")).name, 100)
                path = save_atomically(self.profile.photos_dir, safe_filename(mid, name, ext), attachment)
                m = Message(mid, "in", ts, "photo", filename=name, size=len(attachment),
                            path=str(path), status="received")
            else:
                m = Message(mid, "in", ts, "text", body=clean_text(str(header.get("body", "")), 10000),
                            status="received")
            if self.store.add(m):
                self.emit("message", m)
        await self._send_ack(mid)               # ack after it is safely stored

    async def _send_ack(self, mid: str) -> None:
        box = crypto.encrypt(self.key, self.contact_pubkey, mid.encode())
        try:
            await self.ws.send(json.dumps({"type": "ack", "box": base64.b64encode(box).decode()}))
        except (ConnectionClosed, AttributeError):
            pass  # the sender will resend; we'll ack the duplicate then

    def _handle_ack(self, frame: dict) -> None:
        try:
            mid = crypto.decrypt(self.key, self.contact_pubkey, base64.b64decode(frame["box"])).decode()
        except (crypto.CryptoError, ValueError, KeyError, TypeError):
            return
        m = self.store.get(mid)
        if m and m.direction == "out" and m.status != "delivered":
            self.sent_at.pop(mid, None)
            self._set_status(mid, "delivered")
