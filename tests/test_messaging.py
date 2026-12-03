"""Real clients talking through a real multi-room relay on localhost."""

from __future__ import annotations

import asyncio
import logging
import urllib.request

from conftest import Peer, until
from wire.cli import main
from wire.pairing import join_from_invite, pair_with_contact
from wire.profile import Profile


async def test_live_text_both_ways(net):
    relay, arjun, mira = net
    m = arjun.client.send_text("hi mira")
    await until(lambda: mira.store.get(m.id) is not None, what="mira receives")
    assert mira.store.get(m.id).body == "hi mira"
    await until(lambda: arjun.store.get(m.id).status == "delivered", what="delivered ack")

    reply = mira.client.send_text("hey arjun!")
    await until(lambda: arjun.store.get(reply.id) is not None, what="arjun receives")
    await until(lambda: mira.store.get(reply.id).status == "delivered", what="reply delivered")


async def test_multiple_contacts_and_multiple_pairs_on_one_relay(net):
    """One shared relay serves arjun<->mira, arjun<->sam, and priya<->kabir with zero cross-talk."""
    relay, arjun_mira, mira = net
    url = f"ws://127.0.0.1:{relay.port}"

    # Arjun also pairs with Sam on the same profile & same relay.
    _, sam_inv = pair_with_contact(Profile("arjun"), "sam", url, my_name="arjun")
    join_from_invite(Profile("sam"), sam_inv, my_name="sam")

    # Two strangers (Priya & Kabir) also use the exact same relay.
    _, kabir_inv = pair_with_contact(Profile("priya"), "kabir", url, my_name="priya")
    join_from_invite(Profile("kabir"), kabir_inv, my_name="kabir")

    arjun_sam = Peer("arjun", "sam")
    sam = Peer("sam", "arjun")
    priya = Peer("priya", "kabir")
    kabir = Peer("kabir", "priya")
    peers = [arjun_sam, sam, priya, kabir]
    for p in peers:
        p.start()
    try:
        await until(lambda: all(p.client.can_send for p in peers), what="all pairs online")
        m1 = arjun_mira.client.send_text("only for mira")
        m2 = arjun_sam.client.send_text("only for sam")
        m3 = priya.client.send_text("only for kabir")
        await until(lambda: (
            arjun_mira.store.get(m1.id).status == "delivered"
            and arjun_sam.store.get(m2.id).status == "delivered"
            and priya.store.get(m3.id).status == "delivered"
        ), what="all 3 rooms delivered")

        assert [m.body for m in mira.store.recent()] == ["only for mira"]
        assert [m.body for m in sam.store.recent()] == ["only for sam"]
        assert [m.body for m in kabir.store.recent()] == ["only for kabir"]
    finally:
        for p in peers:
            await p.stop()
            p.store.close()


async def test_http_health_endpoint(net):
    relay, _, _ = net
    body = await asyncio.to_thread(
        lambda: urllib.request.urlopen(f"http://127.0.0.1:{relay.port}/health", timeout=3).read()
    )
    assert body == b"wire relay ok\n"


def test_cli_pair_join_and_contacts(wire_home, capsys):
    main(["--profile", "alice", "pair", "bob", "--as", "alice", "--relay", "wss://wire.example.com"])
    out = capsys.readouterr().out
    invite = next(word for word in out.split() if word.startswith("wire2:"))

    main(["--profile", "bob", "join", invite])
    join_out = capsys.readouterr().out
    assert "Added alice" in join_out

    main(["--profile", "alice", "contacts"])
    contacts_out = capsys.readouterr().out
    assert "bob" in contacts_out and "wss://wire.example.com" in contacts_out


async def test_status_distinguishes_relay_and_contact(net):
    relay, arjun, mira = net
    assert arjun.client.relay_state == "connected" and arjun.client.peer_online
    await mira.stop()
    await until(lambda: not arjun.client.peer_online, what="mira shown offline")
    assert arjun.client.relay_state == "connected"   # relay still fine, contact gone


async def test_pending_while_offline_then_delivered_once(net):
    relay, arjun, mira = net
    await mira.stop()
    await until(lambda: not arjun.client.peer_online)
    m = arjun.client.send_text("are you there?")
    await asyncio.sleep(0.5)
    assert arjun.store.get(m.id).status == "pending"       # stays on sender's device

    mira.start()
    await until(lambda: arjun.store.get(m.id).status == "delivered", what="delivered after reconnect")
    assert mira.count("in") == 1


async def test_reconnect_after_relay_restart(net):
    relay, arjun, mira = net
    await relay.stop()
    await until(lambda: arjun.client.relay_state != "connected", what="relay loss noticed")
    m = arjun.client.send_text("sent while the relay was down")
    assert arjun.store.get(m.id).status == "pending"
    await relay.start()
    await until(lambda: arjun.store.get(m.id).status == "delivered", timeout=15, what="delivered after restart")
    assert mira.count("in") == 1


async def test_wrong_token_is_rejected(net):
    relay, arjun, mira = net
    await arjun.stop()
    arjun.profile.config["token"] = "not-the-real-token-at-all-12345"   # in memory only
    arjun.start()
    await until(lambda: arjun.client.relay_state == "rejected", what="rejection")
    assert mira.client.peer_online is False


async def test_relay_logs_no_secrets(net, caplog):
    relay, arjun, mira = net
    caplog.set_level(logging.DEBUG)
    await arjun.stop()
    await mira.stop()
    arjun.start()
    mira.start()
    await until(lambda: arjun.client.can_send and mira.client.can_send)
    m = arjun.client.send_text("top secret body text")
    await until(lambda: arjun.store.get(m.id).status == "delivered")
    logs = caplog.text
    assert "top secret body text" not in logs
    assert arjun.profile.config["token"] not in logs
    assert arjun.profile.config["peer_hash"] not in logs
    assert arjun.client.my_pubkey not in logs
    assert "participant a connected" in logs   # it does log *that* someone connected
