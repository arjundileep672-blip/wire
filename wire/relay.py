"""The Wire relay: a stateless WebSocket server that connects any number of pairs.

How rooms work without a database on the server:
  * When two people pair, their clients create two separate random tokens
    (token_a and token_b) and compute:
        room = sha256("wire-room-v1:" + sha256(token_a) + ":" + sha256(token_b))[:32]
  * Person A connects with (room, slot="a", token=token_a, peer_hash=sha256(token_b)).
  * Person B connects with (room, slot="b", token=token_b, peer_hash=sha256(token_a)).
  * The relay hashes the given token, recomputes `room`, and checks that it matches.
    Anyone without one of the two tokens cannot land in that room, and a bad token
    is rejected immediately — yet the relay stores nothing on disk and survives restarts.

What the relay never does: store messages, read them (they are end-to-end encrypted),
or log message contents, photos, tokens, hashes, names or keys.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import ssl
from http import HTTPStatus

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

log = logging.getLogger("wire.relay")

MAX_FRAME_BYTES = 8 * 1024 * 1024   # a 5 MB photo is ~6.7 MB once encrypted + base64
FORWARDED_TYPES = {"msg", "ack"}     # encrypted payloads the relay passes along
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
ROOM_RE = re.compile(r"^[0-9a-f]{32}$")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def derive_room(slot: str, token: str, peer_hash: str) -> str:
    """Compute the 32-hex room id from one participant's token and the other's hash."""
    my_hash = hash_token(token)
    ha, hb = (my_hash, peer_hash) if slot == "a" else (peer_hash, my_hash)
    return hashlib.sha256(f"wire-room-v1:{ha}:{hb}".encode()).hexdigest()[:32]


def _http_health_check(conn: ServerConnection, request):
    """Reply 200 OK to plain HTTP probes (Render, Fly.io, Railway health checks)."""
    if request.path == "/health" or request.headers.get("Upgrade", "").lower() != "websocket":
        return conn.respond(HTTPStatus.OK, "wire relay ok\n")
    return None


class Relay:
    def __init__(self, max_rooms: int = 2000):
        self.max_rooms = max_rooms
        # room_id -> {slot ("a"|"b") -> (ws, pubkey)}
        self.rooms: dict[str, dict[str, tuple[ServerConnection, str]]] = {}

    def verify_hello(self, hello: dict) -> tuple[str, str, str] | None:
        room = str(hello.get("room", ""))
        slot = str(hello.get("slot", ""))
        token = str(hello.get("token", ""))
        peer_hash = str(hello.get("peer_hash", ""))
        pubkey = str(hello.get("pubkey", ""))
        if (slot not in ("a", "b") or len(token) < 16 or not ROOM_RE.match(room)
                or not HEX64_RE.match(peer_hash) or not HEX64_RE.match(pubkey)):
            return None
        if not hmac.compare_digest(derive_room(slot, token, peer_hash), room):
            return None
        return room, slot, pubkey

    async def handler(self, ws: ServerConnection) -> None:
        # 1. First frame must be a valid hello for a room slot.
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
            if not isinstance(hello, dict):
                raise ValueError("hello must be an object")
        except (asyncio.TimeoutError, ValueError, ConnectionClosed):
            await ws.close(4000, "bad hello")
            return

        verified = self.verify_hello(hello)
        if verified is None:
            log.info("rejected a connection (bad credentials)")
            await ws.close(4001, "unauthorized")
            return
        room, slot, pubkey = verified

        if room not in self.rooms and len(self.rooms) >= self.max_rooms:
            await ws.close(4003, "relay full")
            return

        # 2. Register in this room. A newer login for the same slot replaces the old one.
        members = self.rooms.setdefault(room, {})
        old = members.get(slot)
        members[slot] = (ws, pubkey)
        if old:
            await old[0].close(4002, "replaced by a newer connection")
        short_room = room[:8]
        log.info("room %s: participant %s connected", short_room, slot)

        peer_slot = "b" if slot == "a" else "a"
        peer = members.get(peer_slot)
        await ws.send(json.dumps({
            "type": "welcome",
            "peer_online": peer is not None,
            "peer_pubkey": peer[1] if peer else None,
        }))
        await self._tell(room, peer_slot, {"type": "peer", "online": True, "peer_pubkey": pubkey})

        # 3. Forward encrypted frames to the other participant in this room, if online.
        try:
            async for raw in ws:
                try:
                    kind = json.loads(raw).get("type")
                except (ValueError, AttributeError):
                    continue
                if kind in FORWARDED_TYPES:
                    peer = self.rooms.get(room, {}).get(peer_slot)
                    if peer:
                        try:
                            await peer[0].send(raw)
                        except ConnectionClosed:
                            pass  # dropped; the sender will retry
        except ConnectionClosed:
            pass
        finally:
            current = self.rooms.get(room)
            if current and current.get(slot, (None,))[0] is ws:
                del current[slot]
                log.info("room %s: participant %s disconnected", short_room, slot)
                if current:
                    await self._tell(room, peer_slot, {"type": "peer", "online": False, "peer_pubkey": None})
                else:
                    del self.rooms[room]

    async def _tell(self, room: str, slot: str, payload: dict) -> None:
        entry = self.rooms.get(room, {}).get(slot)
        if entry:
            try:
                await entry[0].send(json.dumps(payload))
            except ConnectionClosed:
                pass

    async def serve(self, host: str, port: int, ssl_context: ssl.SSLContext | None = None,
                    ready: asyncio.Event | None = None):
        async with serve(self.handler, host, port, max_size=MAX_FRAME_BYTES,
                         ssl=ssl_context, process_request=_http_health_check,
                         ping_interval=20, ping_timeout=20) as server:
            self.port = server.sockets[0].getsockname()[1]
            if ready:
                ready.set()
            await asyncio.Future()  # run forever


def run_relay(host: str, port: int, certfile=None, keyfile=None, max_rooms: int = 2000) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s relay: %(message)s")
    logging.getLogger("websockets").setLevel(logging.WARNING)
    ssl_context = None
    if certfile:
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(certfile, keyfile)
    relay = Relay(max_rooms=max_rooms)
    scheme = "wss" if ssl_context else "ws"
    log.info("listening on %s://%s:%d  (multi-room, max %d pairs; Ctrl+C to stop)",
             scheme, host, port, max_rooms)
    try:
        asyncio.run(relay.serve(host, port, ssl_context))
    except KeyboardInterrupt:
        pass
