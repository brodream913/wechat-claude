import asyncio

import pytest

from fixtures import BASE, build
from wechat_claude.config import Settings, wxid_from_db_dir


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("WECHAT_CLAUDE_HOME", str(tmp_path / "home"))
    enc = tmp_path / "xwechat_files" / "wxid_me_ab12" / "db_storage"
    keys = build(tmp_path / "plain", enc)
    Settings(db_dir=enc, my_wxid=wxid_from_db_dir(enc), keys=keys).save()
    from wechat_claude import server as srv
    monkeypatch.setattr(srv, "_store", None)
    return srv


def test_tools_listed(server):
    tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
    assert set(tools) == {"list_recent_chats", "find_contacts", "read_messages",
                          "search_messages", "send_message"}
    assert tools["send_message"].annotations.destructive_hint is True
    assert tools["read_messages"].annotations.read_only_hint is True


def test_read_tools(server):
    assert server.list_recent_chats()["chats"][0]["chat"] == "Hiking Club"
    out = server.read_messages("Alice", since="2020-01-01")
    assert out["chat"]["id"] == "wxid_alice" and len(out["messages"]) == 3
    assert "error" in server.read_messages("Bob")
    assert "error" in server.read_messages("Alice", since="tomorrow")
    assert server.find_contacts("hiking")["matches"][0]["type"] == "group"


def test_send_guards(server, monkeypatch):
    assert "error" in server.send_message("Alice", "   ")
    assert "error" in server.send_message("Bob", "hi")  # two contacts named Bob
    monkeypatch.setenv("WECHAT_CLAUDE_DISABLE_SEND", "1")
    assert "turned off" in server.send_message("Alice", "hi")["error"]


def test_send_confirms_from_db(server, monkeypatch, tmp_path):
    from wechat_claude import sender
    sent = {}

    def fake_type(name, text):
        sent["name"] = name
        # Simulate WeChat writing the message into its database.
        from fixtures import ALICE
        s = server.store()
        build(tmp_path / "plain", s.settings.db_dir,
              extra_messages=[(ALICE, (9, 1, int(__import__("time").time()), 9, 1, text.encode(), 0))])
    monkeypatch.setattr(sender, "type_message", fake_type)
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    out = server.send_message("alice88", "running 5 min late")
    assert sent["name"] == "Alice"
    assert out == {"status": "sent", "chat": "Alice", "verified": True}
