"""SQLite history: stable ids prevent duplicates."""

from wire.store import Message, Store


def test_duplicate_ids_are_ignored(tmp_path):
    s = Store(tmp_path / "h.db")
    m = Message("a" * 32, "in", 1.0, "text", body="hi", status="received")
    assert s.add(m) is True
    assert s.add(m) is False
    assert len(s.recent()) == 1


def test_undelivered_and_status(tmp_path):
    s = Store(tmp_path / "h.db")
    s.add(Message("1" * 32, "out", 1.0, "text", body="a"))
    s.add(Message("2" * 32, "out", 2.0, "text", body="b"))
    s.set_status("1" * 32, "delivered")
    assert [m.body for m in s.undelivered()] == ["b"]
