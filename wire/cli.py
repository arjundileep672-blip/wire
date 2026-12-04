"""Command line entry point: the `wire` command.

    wire pair mira --relay wss://...      pair with a friend and get their invite
    wire join wire2:...                   accept a friend's invite
    wire chat mira                        open your conversation with mira
    wire contacts                         list all paired contacts
    wire config --relay wss://...         save your default relay URL / display name
    wire relay                            run a multi-user relay server
    wire relay --dev                      local relay + demo profiles arjun & mira
"""

from __future__ import annotations

import argparse
import os
import sys

from .client import check_relay_url
from .pairing import ensure_dev_pairing, join_from_invite, pair_with_contact
from .profile import PUBLIC_RELAY_URL, Profile
from .relay import run_relay


def _profile_flag(profile_name: str) -> str:
    return "" if profile_name == "default" else f" --profile {profile_name}"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wire", description="Two-person end-to-end encrypted terminal messenger.")
    p.add_argument("--profile", default="default", help="local profile name (default: 'default')")
    sub = p.add_subparsers(dest="command", required=True)

    chat = sub.add_parser("chat", help="open a conversation with a paired contact")
    chat.add_argument("contact", nargs="?", help="contact name, e.g. mira (optional if you have one contact)")
    chat.add_argument("--insecure", action="store_true", help="allow plain ws:// to a non-local relay")

    pair = sub.add_parser("pair", help="create a pairing for a contact and print their invite")
    pair.add_argument("contact", help="their display name, e.g. mira")
    pair.add_argument("--as", dest="my_name", help="your display name (saved as your default)")
    pair.add_argument("--relay", help="relay URL, e.g. wss://wire.example.com")
    pair.add_argument("--insecure", action="store_true", help="allow plain ws:// to a non-local relay")

    for cmd_name in ("join", "setup"):
        join = sub.add_parser(cmd_name, help="accept a wire2:... invite from a friend")
        join.add_argument("invite", help="the wire2:... invite string")
        join.add_argument("--as", dest="my_name", help="override your local display name")
        join.add_argument("--contact", dest="contact_override", help="override the local label for this contact")

    sub.add_parser("contacts", help="list paired contacts in this profile")

    cfg = sub.add_parser("config", help="view or set your default relay URL and display name")
    cfg.add_argument("--relay", help="default relay URL for future `wire pair` commands")
    cfg.add_argument("--name", help="your default display name")

    relay = sub.add_parser("relay", help="run a Wire relay server (supports many independent pairs)")
    relay.add_argument("--dev", action="store_true", help="local demo: also pair profiles 'arjun' and 'mira'")
    relay.add_argument("--host", default=os.environ.get("WIRE_HOST", "127.0.0.1"),
                       help="address to listen on (default 127.0.0.1, or WIRE_HOST)")
    relay.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")),
                       help="port to listen on (default 8765, or PORT)")
    relay.add_argument("--max-rooms", type=int, default=int(os.environ.get("WIRE_MAX_ROOMS", "2000")),
                       help="maximum simultaneous active rooms in memory (default 2000)")
    relay.add_argument("--certfile", help="TLS certificate (serve wss:// directly)")
    relay.add_argument("--keyfile", help="TLS private key")
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "chat":
        cmd_chat(args)
    elif args.command == "pair":
        cmd_pair(args)
    elif args.command in ("join", "setup"):
        cmd_join(args)
    elif args.command == "contacts":
        cmd_contacts(args)
    elif args.command == "config":
        cmd_config(args)
    elif args.command == "relay":
        cmd_relay(args)


def cmd_pair(args) -> None:
    profile = Profile(args.profile)
    try:
        relay_url = profile.resolve_relay_url(args.relay)
        check_relay_url(relay_url, args.insecure)
        contact, invite = pair_with_contact(profile, args.contact, relay_url, my_name=args.my_name)
    except ValueError as e:
        sys.exit(str(e))
    if args.relay and not profile.config.get("default_relay"):
        profile.config["default_relay"] = relay_url
        profile.save()
    pf = _profile_flag(args.profile)
    print(f"Paired with {contact.contact_name} (via {relay_url}).\n")
    print(f"1. Send this command privately to {contact.contact_name}:\n")
    print(f"     wire join {invite}\n")
    print(f"2. Open your chat anytime with:\n")
    print(f"     wire{pf} chat {contact.contact_name}")


def cmd_join(args) -> None:
    profile = Profile(args.profile)
    try:
        contact = join_from_invite(profile, args.invite, my_name=args.my_name,
                                   contact_override=args.contact_override)
    except ValueError as e:
        sys.exit(str(e))
    if not profile.config.get("default_relay"):
        profile.config["default_relay"] = contact.config["relay_url"]
        profile.save()
    pf = _profile_flag(args.profile)
    print(f"Added {contact.contact_name} (you are {contact.my_name}).")
    print(f"Start chatting with:  wire{pf} chat {contact.contact_name}")


def cmd_contacts(args) -> None:
    profile = Profile(args.profile)
    contacts = profile.list_contacts()
    if not contacts:
        print("No contacts paired yet. Run `wire pair <name> --relay wss://...` or `wire join <invite>`.")
        return
    for c in contacts:
        state = "verified ✓" if c.config.get("contact_verified") else (
            "unverified" if c.config.get("contact_pubkey") else "waiting for key")
        print(f"  {c.contact_name:<16} {state:<16} {c.config['relay_url']}")


def cmd_config(args) -> None:
    profile = Profile(args.profile)
    profile.ensure_identity()
    if args.relay:
        profile.config["default_relay"] = args.relay.strip().rstrip("/")
    if args.name:
        profile.config["my_name"] = args.name.strip()
    if args.relay or args.name:
        profile.save()
    print(f"Profile:        {profile.name}")
    print(f"Display name:   {profile.config.get('my_name') or '(not set)'}")
    print(f"Default relay:  {profile.config.get('default_relay') or PUBLIC_RELAY_URL or '(not set)'}")
    print(f"Contacts:       {len(profile.list_contacts())}")


def cmd_chat(args) -> None:
    profile = Profile(args.profile)
    contacts = profile.list_contacts()
    if not contacts:
        sys.exit(
            f"No contacts in profile '{args.profile}' yet.\n"
            f"  * Pair with someone:  wire pair <name> --relay wss://...\n"
            f"  * Accept an invite:   wire join <invite>\n"
            f"  * Local 2-window demo: wire relay --dev"
        )
    if args.contact:
        contact = profile.get_contact(args.contact)
        if contact is None:
            names = ", ".join(c.contact_name for c in contacts)
            sys.exit(f"No contact '{args.contact}' in profile '{args.profile}'. Paired contacts: {names}")
    elif len(contacts) == 1:
        contact = contacts[0]
    else:
        names = ", ".join(c.contact_name for c in contacts)
        sys.exit(f"Choose a contact (`wire chat <name>`): {names}")

    try:
        check_relay_url(contact.config["relay_url"], args.insecure)
    except ValueError as e:
        sys.exit(str(e))
    from .ui import WireApp
    WireApp(contact).run()


def cmd_relay(args) -> None:
    if args.dev:
        ensure_dev_pairing(args.port)
        print("Dev mode: profiles 'arjun' and 'mira' are ready. In two other terminals run:")
        print("  wire --profile arjun chat mira")
        print("  wire --profile mira chat arjun")
    run_relay(args.host, args.port, args.certfile, args.keyfile, max_rooms=args.max_rooms)


if __name__ == "__main__":
    main()
