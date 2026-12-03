"""Shared test helpers: a temporary Wire home, a real multi-room relay, and headless clients."""

from __future__ import annotations

import asyncio
import contextlib
import socket

import pytest

from wire.client import WireClient
from wire.pairing import join_from_invite, pair_with_contact
from wire.profile import Profile
from wire.relay import Relay
from wire.store import Store


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def until(condition, timeout: float = 8.0, what: str = "condition") -> None:
    """Wait until condition() is true, polling quickly."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.02)


class Peer:
    """A headless Wire client (no UI) for one paired conversation."""

    def __init__(self, profile_name: str, contact_name: str | None = None):
        self.user = Profile(profile_name).load()
        contact = self.user.get_contact(contact_name) if contact_name else self.user.list_contacts()[0]
        assert contact is not None, f"no contact {contact_name!r} in {profile_name!r}"
        self.profile = contact
        self.store = Store(contact.db_path)
        self.events: list[tuple[str, object]] = []
        self.client = WireClient(contact, self.store, lambda k, d: self.events.append((k, d)))
        self.task: asyncio.Task | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self.client.run())

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
            self.task = None
        self.client.ws = None
        self.client.peer_online = False

    def count(self, direction: str | None = None) -> int:
        q = "SELECT COUNT(*) FROM messages" + (" WHERE direction=?" if direction else "")
        return self.store.db.execute(q, (direction,) if direction else ()).fetchone()[0]


class RelayRunner:
    def __init__(self, port: int):
        self.port = port
        self.relay: Relay | None = None
        self.task: asyncio.Task | None = None

    async def start(self) -> None:
        self.relay = Relay()
        ready = asyncio.Event()
        self.task = asyncio.create_task(self.relay.serve("127.0.0.1", self.port, ready=ready))
        await asyncio.wait_for(ready.wait(), 5)

    async def stop(self) -> None:
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task


@pytest.fixture
def wire_home(tmp_path, monkeypatch):
    monkeypatch.setenv("WIRE_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.fixture
def paired(wire_home):
    """Profiles 'arjun' and 'mira' paired to a relay on a free local port."""
    port = free_port()
    _, invite = pair_with_contact(Profile("arjun"), "mira", f"ws://127.0.0.1:{port}", my_name="arjun")
    join_from_invite(Profile("mira"), invite, my_name="mira")
    return port


@pytest.fixture
async def net(paired):
    """A running relay plus two started headless clients."""
    port = paired
    relay = RelayRunner(port)
    await relay.start()
    arjun, mira = Peer("arjun", "mira"), Peer("mira", "arjun")
    arjun.start()
    mira.start()
    await until(lambda: arjun.client.can_send and mira.client.can_send, what="both online")
    yield relay, arjun, mira
    await arjun.stop()
    await mira.stop()
    await relay.stop()
    arjun.store.close()
    mira.store.close()
