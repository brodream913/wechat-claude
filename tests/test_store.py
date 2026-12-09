import sqlite3

import pytest

from wechat_claude import cache as cache_mod
from wechat_claude.cache import DecryptedDB, WrongKeyError, read_wal_frames
from wechat_claude.config import Settings, wxid_from_db_dir
from wechat_claude.store import AmbiguousChat, ChatNotFound, WeChatStore

from fixtures import ALICE, BASE, GROUP, KEYS, ME, build


@pytest.fixture
def env(tmp_path):
    enc = tmp_path / "xwechat_files" / "wxid_me_ab12" / "db_storage"
    keys = build(tmp_path / "plain", enc)
    settings = Settings(db_dir=enc, my_wxid=wxid_from_db_dir(enc), keys=keys)
    return settings, WeChatStore(settings, cache_root=tmp_path / "cache"), tmp_path


def test_wxid_from_folder(env):
    settings, store, _ = env
    assert settings.my_wxid == ME
    assert store.confirm_my_wxid("wxid_wrong") == ME


def test_recent_chats(env):
    _, store, _ = env
    chats = store.recent_chats(10)
    assert [c["chat"] for c in chats] == ["Hiking Club", "Alice"]
    assert chats[0]["unread"] == 3
    assert [c["chat"] for c in store.recent_chats(10, unread_only=True)] == ["Hiking Club"]


def test_read_messages(env):
    _, store, _ = env
    contact, msgs = store.read_messages("alice", limit=10)
    assert contact.username == ALICE
    assert [(m["from"], m["text"]) for m in msgs] == [
        ("Alice", "dinner tomorrow?"), ("me", "yes! where?"), ("Alice", "see you at 7")]
    _, last = store.read_messages("Alice", limit=1)
    assert last[0]["text"] == "see you at 7"
    _, group = store.read_messages("Hiking Club")
    assert group[0]["kind"] == "article"
    assert "Trail map" in group[0]["text"]
    assert group[1]["from"] == "me"
    assert group[2] == {"time": group[2]["time"], "from": "Alice", "text": "trail is muddy"}


def test_resolve_chat(env):
    _, store, _ = env
    assert store.resolve_chat("alice88").username == ALICE
    assert store.resolve_chat(GROUP).username == GROUP
    with pytest.raises(AmbiguousChat):
        store.resolve_chat("Bob")
    with pytest.raises(ChatNotFound):
        store.resolve_chat("nobody here")


def test_search(env, monkeypatch):
    _, store, _ = env
    monkeypatch.setattr("time.time", lambda: BASE + 100)
    hits = store.search_messages("MUDDY")
    assert [(h["chat"], h["text"]) for h in hits] == [("Hiking Club", "trail is muddy")]
    assert store.search_messages("see you", chat="Alice")[0]["text"] == "see you at 7"


def test_incremental_refresh(env, monkeypatch):
    settings, store, tmp = env
    store.read_messages("Alice")
    db = store._dbs["message/message_0.db"]
    build(tmp / "plain", settings.db_dir,
          extra_messages=[(ALICE, (4, 1, BASE + 60, 4, 1, "on my way".encode(), 0))])
    calls = []
    real = cache_mod.decrypt_page
    monkeypatch.setattr(cache_mod, "decrypt_page", lambda *a: calls.append(a[2]) or real(*a))
    db._stamp = None
    _, msgs = store.read_messages("Alice", limit=1)
    assert msgs[-1]["text"] == "on my way"
    total = settings.db_dir.joinpath("message/message_0.db").stat().st_size // 4096
    assert 0 < len(calls) < total
    assert store.latest_from_me(ALICE, BASE + 55)[0]["parsed"]["content"] == "on my way"
    assert store.find_my_message_anywhere("on   my way", BASE + 55) == ["Alice"]


def test_wrong_key(env, tmp_path):
    settings, _, _ = env
    db = DecryptedDB(settings.db_dir / "contact/contact.db", b"\x01" * 32, tmp_path / "x.db")
    with pytest.raises(WrongKeyError):
        db.refresh()


def test_wal_reader(tmp_path):
    path = tmp_path / "w.db"
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE t(x)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    frames, size = read_wal_frames(tmp_path / "w.db-wal")
    assert frames and size >= 2
    conn.close()
