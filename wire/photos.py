"""Photo validation and safe local storage."""

from __future__ import annotations

import os
import re
from pathlib import Path

MAX_PHOTO_BYTES = 5 * 1024 * 1024  # 5 MB

JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class PhotoError(Exception):
    """A photo was rejected; the message is safe to show the user."""


def detect_type(data: bytes) -> str | None:
    """Return 'jpg' or 'png' based on the file's first bytes, else None."""
    if data.startswith(JPEG_MAGIC):
        return "jpg"
    if data.startswith(PNG_MAGIC):
        return "png"
    return None


def check_photo(data: bytes) -> str:
    """Validate size and type. Returns the extension ('jpg'/'png')."""
    if len(data) > MAX_PHOTO_BYTES:
        raise PhotoError(f"photo is {human_size(len(data))}; the limit is 5 MB")
    ext = detect_type(data)
    if ext is None:
        raise PhotoError("only JPEG and PNG photos are supported")
    return ext


def read_photo(path_text: str) -> tuple[bytes, str]:
    """Read a photo given what the user typed after /photo.

    Spaces in paths are fine; surrounding quotes are removed. Returns (data, filename).
    """
    cleaned = path_text.strip().strip('"').strip("'")
    if not cleaned:
        raise PhotoError("usage: /photo <path>")
    path = Path(os.path.expanduser(cleaned))
    if not path.is_file():
        raise PhotoError(f"file not found: {path}")
    if path.stat().st_size > MAX_PHOTO_BYTES:
        raise PhotoError(f"photo is {human_size(path.stat().st_size)}; the limit is 5 MB")
    data = path.read_bytes()
    check_photo(data)
    return data, path.name


def safe_filename(message_id: str, original: str, ext: str) -> str:
    """Build a filename we control: '<id prefix>-<cleaned name>.<ext>'.

    Directory parts, odd characters and wrong extensions from the sender are dropped,
    so a received name can never escape the photos folder.
    """
    stem = Path(original.replace("\\", "/")).name   # drop any directory parts
    stem = Path(stem).stem
    stem = re.sub(r"[^A-Za-z0-9 ._-]", "_", stem).strip(" .")[:60] or "photo"
    prefix = re.sub(r"[^A-Za-z0-9]", "", message_id)[:8] or "msg"
    return f"{prefix}-{stem}.{ext}"


def save_atomically(folder: Path, filename: str, data: bytes) -> Path:
    """Write to a temp file, then rename, so a half-written photo never appears."""
    folder.mkdir(parents=True, exist_ok=True)
    final = (folder / filename).resolve()
    if final.parent != folder.resolve():
        raise PhotoError("unsafe filename")
    tmp = final.with_name(final.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, final)
    return final


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"
