"""Local chat history in SQLite. Lives only on this device."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

# Outgoing status flow:  pending -> sending -> delivered   (or failed)
# Incoming messages are stored with status "received".


@dataclass
class Message:
    id: str              # stable UUID chosen by the sender; used to de-duplicate
    direction: str       # "out" (you sent it) or "in" (you received it)
    ts: float            # sender's unix timestamp
    kind: str            # "text" or "photo"
    body: str = ""       # text, empty for photos
    filename: str = ""   # photo: original filename (display only)
    size: int = 0        # photo: size in bytes
    path: str = ""       # photo: where the file is stored locally
    status: str = "pending"


SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id        TEXT PRIMARY KEY,
    direction TEXT NOT NULL,
    ts        REAL NOT NULL,
    kind      TEXT NOT NULL,
    body      TEXT NOT NULL DEFAULT '',
    filename  TEXT NOT NULL DEFAULT '',
    size      INTEGER NOT NULL DEFAULT 0,
    path      TEXT NOT NULL DEFAULT '',
    status    TEXT NOT NULL
);
"""

COLUMNS = "id, direction, ts, kind, body, filename, size, path, status"


class Store:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(str(path))
        self.db.execute(SCHEMA)
        self.db.commit()

    def add(self, m: Message) -> bool:
        """Insert a message. Returns False if that id already exists (a retry)."""
        cur = self.db.execute(
            f"INSERT OR IGNORE INTO messages ({COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?)",
            (m.id, m.direction, m.ts, m.kind, m.body, m.filename, m.size, m.path, m.status),
        )
        self.db.commit()
        return cur.rowcount == 1

    def get(self, message_id: str) -> Message | None:
        row = self.db.execute(f"SELECT {COLUMNS} FROM messages WHERE id=?", (message_id,)).fetchone()
        return Message(*row) if row else None

    def set_status(self, message_id: str, status: str) -> None:
        self.db.execute("UPDATE messages SET status=? WHERE id=?", (status, message_id))
        self.db.commit()

    def recent(self, limit: int = 500) -> list[Message]:
        rows = self.db.execute(
            f"SELECT {COLUMNS} FROM (SELECT * FROM messages ORDER BY ts DESC LIMIT ?) ORDER BY ts",
            (limit,),
        ).fetchall()
        return [Message(*r) for r in rows]

    def undelivered(self) -> list[Message]:
        rows = self.db.execute(
            f"SELECT {COLUMNS} FROM messages WHERE direction='out' "
            "AND status IN ('pending','sending') ORDER BY ts"
        ).fetchall()
        return [Message(*r) for r in rows]

    def close(self) -> None:
        self.db.close()
