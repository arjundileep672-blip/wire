"""Encryption, fingerprints, invites and key-change handling."""

from __future__ import annotations

import asyncio

import pytest
from nacl.public import PrivateKey

from conftest import Peer, until
from wire import crypto
from wire.client import check_relay_url
from wire.pairing import join_from_invite, pair_with_contact, parse_invite
from wire.profile import Profile


def test_encrypt_roundtrip_and_tamper_detection():
    a, b = PrivateKey.generate(), PrivateKey.generate()
    box = crypto.encrypt(a, b.public_key.encode().hex(), b"hello")
    assert b"hello" not in box
    assert crypto.decrypt(b, a.public_key.encode().hex(), box) == b"hello"
    tampered = box[:-1] + bytes([box[-1] ^ 1])
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt(b, a.public_key.encode().hex(), tampered)
    eve = PrivateKey.generate()
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt(eve, a.public_key.encode().hex(), box)


def test_safety_number_is_symmetric_and_60_digits():
    a = PrivateKey.generate().public_key.encode().hex()
    b = PrivateKey.generate().public_key.encode().hex()
    c = PrivateKey.generate().public_key.encode().hex()
    n = crypto.safety_number(a, b)
    assert n == crypto.safety_number(b, a)
    assert len(n.replace(" ", "")) == 60 and n.replace(" ", "").isdigit()
    assert n != crypto.safety_number(a, c)


def test_invite_roundtrip_and_separate_tokens(wire_home):
    arjun = Profile("arjun")
    mira = Profile("mira")
    c_a, invite = pair_with_contact(arjun, "mira", "wss://relay.example", my_name="arjun")
    parsed = parse_invite(invite)
    assert parsed["peer_name"] == "arjun" and parsed["my_name"] == "mira"
    # Arjun's saved config only keeps his own token, never Mira's invite token.
    assert parsed["token"] != c_a.config["token"]
    assert parsed["token"] not in arjun.config_path.read_text()

    c_b = join_from_invite(mira, invite)
    assert c_b.config["room"] == c_a.config["room"]
    assert c_b.config["contact_pubkey"] == arjun.pubkey_hex

    with pytest.raises(ValueError):
        parse_invite("hello")
    with pytest.raises(ValueError):
        parse_invite(invite[:-4] + "AAAA")


def test_remote_plain_ws_refused():
    check_relay_url("ws://127.0.0.1:8765")
    check_relay_url("wss://wire.example.com")
    with pytest.raises(ValueError):
        check_relay_url("ws://wire.example.com")
    check_relay_url("ws://wire.example.com", insecure=True)


async def test_frames_on_the_wire_are_encrypted(net):
    relay, arjun, mira = net
    seen = []
    original = arjun.client.ws.send

    async def spy(frame):
        seen.append(frame)
        await original(frame)

    arjun.client.ws.send = spy
    m = arjun.client.send_text("the eagle lands at noon")
    await until(lambda: arjun.store.get(m.id).status == "delivered")
    assert seen and all("eagle" not in f and m.id not in f for f in seen)


async def test_verify_then_key_change_pauses_sending(net, wire_home):
    relay, arjun, mira = net
    assert crypto.safety_number(arjun.client.my_pubkey, arjun.client.contact_pubkey) == \
        crypto.safety_number(mira.client.my_pubkey, mira.client.contact_pubkey)
    arjun.client.confirm_verification()
    assert arjun.client.key_state == "verified"

    # mira's device gets a brand-new key (e.g. reinstall, or an attacker).
    await mira.stop()
    mira.user.key_path.write_text(PrivateKey.generate().encode().hex())
    mira2 = Peer("mira", "arjun")
    mira2.start()
    await until(lambda: arjun.client.key_state == "changed", what="key change detected")
    notices = [d for k, d in arjun.events if k == "notice"]
    assert any("CHANGED" in n and "old:" in n and "new:" in n for n in notices)

    m = arjun.client.send_text("should wait")
    await asyncio.sleep(1)
    assert arjun.store.get(m.id).status == "pending"
    assert mira2.store.get(m.id) is None

    # After comparing the new safety number out of band, arjun re-verifies.
    assert "Safety number" in arjun.client.verification_text()
    arjun.client.confirm_verification()
    await until(lambda: arjun.store.get(m.id).status == "delivered", what="delivered after re-verify")
    assert mira2.store.get(m.id).body == "should wait"
    await mira2.stop()
    mira2.store.close()
