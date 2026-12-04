"""Where a Wire client keeps its files, identity key, and contacts.

Layout (one folder per profile; default profile is "default"):

    <wire home>/profiles/<profile>/
        config.json                   your display name, default relay, contacts
        identity.key                  your private key (hex). Never leaves this device.
        contacts/<contact>/
            history.db                SQLite chat history with this contact
            photos/                   photos from/to this contact
"""

from __future__ import annotations

import getpass
import json
import os
import re
from pathlib import Path

import platformdirs
from nacl.public import PrivateKey

# If you host a shared public relay for everyone installing your fork/package,
# put its wss:// URL here (users can still override via WIRE_RELAY or `wire config`).
PUBLIC_RELAY_URL = "wss://wire-relay.onrender.com"


def wire_home() -> Path:
    """Root folder for all Wire data. WIRE_HOME overrides it (used by tests)."""
    override = os.environ.get("WIRE_HOME")
    if override:
        return Path(override)
    return Path(platformdirs.user_data_dir("wire", appauthor=False))


def restrict_permissions(path: Path) -> None:
    """Make a file readable by its owner only (best effort; limited on Windows)."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def contact_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]", "_", name.strip().lower()).strip("._")
    if not slug:
        raise ValueError("contact name must contain letters or numbers")
    return slug[:50]


class Contact:
    """One paired conversation inside a Profile (passed to WireClient / WireApp)."""

    def __init__(self, profile: "Profile", key: str):
        self.profile = profile
        self.key = key
        self.dir = profile.dir / "contacts" / key
        self.db_path = self.dir / "history.db"
        self.photos_dir = self.dir / "photos"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.photos_dir.mkdir(exist_ok=True)

    @property
    def config(self) -> dict:
        return self.profile.config["contacts"][self.key]

    def save(self) -> None:
        self.profile.save()

    @property
    def private_key(self) -> PrivateKey:
        return self.profile.private_key

    @property
    def my_name(self) -> str:
        return self.config["my_name"]

    @property
    def contact_name(self) -> str:
        return self.config["contact_name"]


class Profile:
    """One local user profile: your identity keypair and your paired contacts."""

    def __init__(self, name: str = "default"):
        self.name = name
        self.dir = wire_home() / "profiles" / name
        self.config_path = self.dir / "config.json"
        self.key_path = self.dir / "identity.key"
        self.config: dict = {"my_name": "", "default_relay": "", "contacts": {}}
        if self.config_path.exists():
            self.load()

    def exists(self) -> bool:
        return self.config_path.exists() and self.key_path.exists()

    def load(self) -> "Profile":
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.config = {
            "my_name": raw.get("my_name", ""),
            "default_relay": raw.get("default_relay", ""),
            "contacts": raw.get("contacts", {}) if isinstance(raw.get("contacts"), dict) else {},
        }
        return self

    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(self.config, indent=2), encoding="utf-8")
        restrict_permissions(self.config_path)

    def ensure_identity(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if not self.key_path.exists():
            self.key_path.write_text(PrivateKey.generate().encode().hex(), encoding="ascii")
            restrict_permissions(self.key_path)
        if not self.config_path.exists():
            self.save()

    @property
    def private_key(self) -> PrivateKey:
        self.ensure_identity()
        return PrivateKey(bytes.fromhex(self.key_path.read_text(encoding="ascii").strip()))

    @property
    def pubkey_hex(self) -> str:
        return self.private_key.public_key.encode().hex()

    def resolve_my_name(self, explicit: str | None = None) -> str:
        chosen = (explicit or self.config.get("my_name") or getpass.getuser() or "me").strip()
        self.config["my_name"] = chosen
        return chosen

    def resolve_relay_url(self, explicit: str | None = None) -> str:
        url = (explicit or os.environ.get("WIRE_RELAY")
               or self.config.get("default_relay") or PUBLIC_RELAY_URL).strip()
        if not url:
            raise ValueError(
                "No relay URL configured yet.\n"
                "  Pass --relay wss://your-relay.example.com, or save a default once with:\n"
                "  wire config --relay wss://your-relay.example.com"
            )
        return url.rstrip("/")

    def save_contact(self, contact_name: str, data: dict) -> Contact:
        self.ensure_identity()
        key = contact_slug(contact_name)
        self.config.setdefault("contacts", {})[key] = data
        self.save()
        return Contact(self, key)

    def get_contact(self, contact_name: str) -> Contact | None:
        key = contact_slug(contact_name)
        if key not in self.config.get("contacts", {}):
            return None
        return Contact(self, key)

    def list_contacts(self) -> list[Contact]:
        return [Contact(self, k) for k in sorted(self.config.get("contacts", {}))]
