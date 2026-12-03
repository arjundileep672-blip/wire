"""Photo validation, safe storage, and delivery across disconnects."""

from __future__ import annotations

import os
import shutil

import pytest

from conftest import until
from wire.photos import MAX_PHOTO_BYTES, PNG_MAGIC, PhotoError, read_photo, safe_filename


def make_png(path, size: int) -> bytes:
    data = PNG_MAGIC + os.urandom(size - len(PNG_MAGIC))
    path.write_bytes(data)
    return data


def photo_files(peer):
    folder = peer.profile.photos_dir
    return [p for p in folder.iterdir() if p.is_file()]


def test_read_photo_rules(tmp_path):
    good = tmp_path / "my holiday pic.png"
    make_png(good, 1000)
    assert read_photo(f'"{good}"')[1] == "my holiday pic.png"     # quotes + spaces ok
    assert read_photo(str(good))[1] == "my holiday pic.png"
    (tmp_path / "notes.png").write_bytes(b"not really a png")
    with pytest.raises(PhotoError, match="JPEG and PNG"):
        read_photo(str(tmp_path / "notes.png"))
    big = tmp_path / "big.png"
    make_png(big, MAX_PHOTO_BYTES + 1)
    with pytest.raises(PhotoError, match="5 MB"):
        read_photo(str(big))


def test_safe_filename_cannot_escape():
    name = safe_filename("abcdef0123456789", "../../evil\\..\\boot.ini", "png")
    assert "/" not in name and "\\" not in name and ".." not in name.replace("..png", "")
    assert name.endswith(".png") and name.startswith("abcdef01-")


async def test_photo_with_spaces_delivered(net, tmp_path):
    relay, arjun, mira = net
    src = tmp_path / "beach trip 2026.png"
    data = make_png(src, 2 * 1024 * 1024)
    m = arjun.client.send_photo(str(src))
    await until(lambda: arjun.store.get(m.id).status == "delivered", what="photo delivered")
    got = mira.store.get(m.id)
    assert got.filename == "beach trip 2026.png" and got.size == len(data)
    assert open(got.path, "rb").read() == data
    assert os.path.dirname(got.path) == str(mira.profile.photos_dir.resolve())


async def test_near_limit_photo_fits_through_relay(net, tmp_path):
    relay, arjun, mira = net
    src = tmp_path / "big.png"
    data = make_png(src, MAX_PHOTO_BYTES)
    m = arjun.client.send_photo(str(src))
    await until(lambda: arjun.store.get(m.id).status == "delivered", timeout=20)
    assert open(mira.store.get(m.id).path, "rb").read() == data


async def test_disconnect_before_ack_retry_gives_one_message_one_file(net, tmp_path):
    """mira saves the photo but her connection dies before the ack is sent.
    arjun must retry; mira must recognise the id and not save it twice."""
    relay, arjun, mira = net
    real_ack = mira.client._send_ack
    dropped = []

    async def drop_first_ack(mid):
        if not dropped:
            dropped.append(mid)
            await mira.client.ws.close()       # connection lost mid-delivery
            return
        await real_ack(mid)

    mira.client._send_ack = drop_first_ack
    src = tmp_path / "cat photo.png"
    data = make_png(src, 3 * 1024 * 1024)
    m = arjun.client.send_photo(str(src))

    await until(lambda: dropped, what="first delivery cut off")
    assert arjun.store.get(m.id).status == "sending"            # not delivered yet
    await until(lambda: arjun.store.get(m.id).status == "delivered", timeout=20, what="retry delivered")

    assert mira.count("in") == 1
    files = photo_files(mira)
    assert len(files) == 1 and files[0].read_bytes() == data
    assert not list(mira.profile.photos_dir.glob("*.part"))


async def test_relay_cut_during_transfer_still_one_complete_file(net, tmp_path):
    """The relay drops arjun's connection right as the photo goes out."""
    relay, arjun, mira = net
    src = tmp_path / "dog.png"
    data = make_png(src, 4 * 1024 * 1024)
    m = arjun.client.send_photo(str(src))
    room = arjun.profile.config["room"]
    await relay.relay.rooms[room]["a"][0].close()   # kill arjun's link at the relay
    await until(lambda: arjun.store.get(m.id).status == "delivered", timeout=20, what="delivered")
    assert mira.count("in") == 1
    files = photo_files(mira)
    assert len(files) == 1 and files[0].read_bytes() == data


async def test_sender_keeps_copy_if_original_moves(net, tmp_path):
    relay, arjun, mira = net
    await mira.stop()
    src = tmp_path / "moving.png"
    data = make_png(src, 5000)
    m = arjun.client.send_photo(str(src))
    shutil.move(src, tmp_path / "elsewhere.png")            # original gone
    mira.start()
    await until(lambda: arjun.store.get(m.id).status == "delivered", what="delivered from copy")
    assert open(mira.store.get(m.id).path, "rb").read() == data
