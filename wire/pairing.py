"""Self-service pairing: any two people can pair through a relay without server access.

1. Person A runs:  wire pair mira --relay wss://relay.example.com
   * Creates two separate random tokens (token_a for A, token_b for Mira) and derives
     the room id from their SHA-256 hashes.
   * Saves only token_a on A's device, and prints a `wire2:...` invite for Mira.

2. Mira runs:      wire join wire2:...
   * Saves token_b and A's initial public key on Mira's device, and generates Mira's
     own keypair locally (her private key never leaves her laptop).
"""

from __future__ import annotations

import base64
import json
import secrets

from .profile import Contact, Profile
from .relay import HEX64_RE, ROOM_RE, derive_room, hash_token

INVITE_PREFIX = "wire2:"


def make_invite(relay_url: str, room: str, slot: str, token: str, peer_hash: str,
                inviter_name: str, invitee_name: str, inviter_pubkey: str) -> str:
    payload = {
        "relay": relay_url,
        "room": room,
        "slot": slot,
        "token": token,
        "peer_hash": peer_hash,
        "peer_name": inviter_name,
        "my_name": invitee_name,
        "peer_pubkey": inviter_pubkey,
    }
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    return INVITE_PREFIX + encoded


def parse_invite(invite: str) -> dict:
    invite = invite.strip()
    if not invite.startswith(INVITE_PREFIX):
        raise ValueError("that does not look like a Wire invite (it should start with 'wire2:')")
    try:
        raw = json.loads(base64.urlsafe_b64decode(invite[len(INVITE_PREFIX):]))
        fields = ("relay", "room", "slot", "token", "peer_hash", "peer_name", "my_name")
        info = {k: str(raw[k]) for k in fields}
        if raw.get("peer_pubkey"):
            info["peer_pubkey"] = str(raw["peer_pubkey"])
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError("the invite is damaged; copy it again") from e

    if (info["slot"] not in ("a", "b") or not ROOM_RE.match(info["room"])
            or not HEX64_RE.match(info["peer_hash"])
            or derive_room(info["slot"], info["token"], info["peer_hash"]) != info["room"]):
        raise ValueError("the invite failed verification; copy it again")
    if "peer_pubkey" in info and not HEX64_RE.match(info["peer_pubkey"]):
        raise ValueError("the invite contains an invalid public key")
    return info


def pair_with_contact(profile: Profile, contact_name: str, relay_url: str,
                      my_name: str | None = None) -> tuple[Contact, str]:
    """Create a new paired conversation in `profile` and return (Contact, invite_str)."""
    profile.ensure_identity()
    me = profile.resolve_my_name(my_name)
    them = contact_name.strip()
    if not them:
        raise ValueError("contact name cannot be empty")

    token_a, token_b = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    ha, hb = hash_token(token_a), hash_token(token_b)
    room = derive_room("a", token_a, hb)

    contact = profile.save_contact(them, {
        "relay_url": relay_url,
        "room": room,
        "slot": "a",
        "token": token_a,
        "peer_hash": hb,
        "my_name": me,
        "contact_name": them,
        "contact_pubkey": None,
        "contact_verified": False,
    })
    invite = make_invite(relay_url, room, "b", token_b, ha, me, them, profile.pubkey_hex)
    return contact, invite


def join_from_invite(profile: Profile, invite: str, my_name: str | None = None,
                     contact_override: str | None = None) -> Contact:
    """Save a contact from a friend's `wire2:...` invite."""
    info = parse_invite(invite)
    profile.ensure_identity()
    me = profile.resolve_my_name(my_name or info["my_name"])
    them = (contact_override or info["peer_name"]).strip()
    return profile.save_contact(them, {
        "relay_url": info["relay"],
        "room": info["room"],
        "slot": info["slot"],
        "token": info["token"],
        "peer_hash": info["peer_hash"],
        "my_name": me,
        "contact_name": them,
        "contact_pubkey": info.get("peer_pubkey"),
        "contact_verified": False,
    })


def ensure_dev_pairing(port: int) -> None:
    """Ensure local demo profiles 'arjun' and 'mira' are paired for localhost:`port`."""
    url = f"ws://127.0.0.1:{port}"
    arjun, mira = Profile("arjun"), Profile("mira")
    c_a = arjun.get_contact("mira")
    c_b = mira.get_contact("arjun")
    if (c_a and c_b and c_a.config.get("relay_url") == url
            and c_a.config.get("room") and c_a.config.get("room") == c_b.config.get("room")):
        return
    _, invite = pair_with_contact(arjun, "mira", relay_url=url, my_name="arjun")
    join_from_invite(mira, invite, my_name="mira")
