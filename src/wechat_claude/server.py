"""MCP server that lets Claude read and send your WeChat messages."""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .config import Settings
from .store import AmbiguousChat, ChatNotFound, WeChatStore

INSTRUCTIONS = """\
Tools for the user's own personal WeChat account on this Windows PC.
- Chats are identified by a contact's remark, nickname, WeChat ID, or the `id` returned by
  other tools. If a name is ambiguous, the tool lists the candidates: pick one by `id`.
- Times are in this computer's local time zone.
- send_message posts as the user to real people. Only send when the user asked for that
  message, to that chat, in this conversation. Show the exact text first if you wrote it.
"""

mcp = MCPServer("wechat", instructions=INSTRUCTIONS)

_store: WeChatStore | None = None
_store_lock = threading.Lock()
_last_send = 0.0
MAX_SEND_CHARS = 2000
MIN_SEND_INTERVAL = 5.0


def store() -> WeChatStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = WeChatStore(Settings.load())
        return _store


def _parse_date(value: str | None, end_of_day: bool = False) -> int | None:
    if not value:
        return None
    value = value.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(value, fmt)
            if fmt == "%Y-%m-%d" and end_of_day:
                dt += timedelta(days=1)
            return int(dt.timestamp())
        except ValueError:
            continue
    raise ValueError(f"Use YYYY-MM-DD or 'YYYY-MM-DD HH:MM' for dates, not '{value}'.")


def _norm(text: str) -> str:
    return " ".join(text.split())


def _err(exc: Exception) -> dict:
    return {"error": str(exc)}


READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)


@mcp.tool(annotations=READ)
def list_recent_chats(limit: int = 20, unread_only: bool = False) -> dict:
    """List the most recent WeChat conversations, newest first, with the last message
    preview and unread count. Set unread_only to see only chats with unread messages."""
    try:
        return {"chats": store().recent_chats(max(1, min(limit, 100)), unread_only)}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ)
def find_contacts(query: str, limit: int = 20) -> dict:
    """Search contacts and groups by remark, nickname, WeChat ID or wxid."""
    try:
        return {"matches": [c.as_dict() for c in store().find_contacts(query, max(1, min(limit, 100)))]}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ)
def read_messages(chat: str, limit: int = 50, since: str | None = None,
                  until: str | None = None) -> dict:
    """Read messages from one chat (contact or group), oldest first.

    Returns the latest `limit` messages, optionally within a date range.
    since/until: 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM' in local time (until is inclusive
    of that day). To page back, pass the time of the oldest message you have as `until`.
    """
    try:
        contact, messages = store().read_messages(
            chat, max(1, min(limit, 500)),
            before=_parse_date(until, end_of_day=True), after=_parse_date(since))
        return {"chat": contact.as_dict(), "messages": messages}
    except (AmbiguousChat, ChatNotFound, ValueError) as exc:
        return _err(exc)
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ)
def search_messages(query: str, chat: str | None = None, days: int = 30,
                    limit: int = 50) -> dict:
    """Find messages containing `query` (case-insensitive), newest first.
    Optionally limit to one chat. `days` looks back that many days (0 = all history,
    which can be slow)."""
    try:
        return {"results": store().search_messages(query, chat, max(0, days), max(1, min(limit, 200)))}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                      idempotent_hint=False, open_world_hint=True))
def send_message(chat: str, text: str) -> dict:
    """Send a text message as the user, to one contact or group, through the WeChat app.

    This really sends: only call it when the user asked for this message to go to this
    chat. WeChat must be open and logged in; the window comes to the front briefly.
    Afterwards the tool checks WeChat's own records to confirm where the message went.
    """
    global _last_send
    text = text.strip()
    if not text:
        return _err(ValueError("The message is empty."))
    if len(text) > MAX_SEND_CHARS:
        return _err(ValueError(f"Messages are limited to {MAX_SEND_CHARS} characters."))
    if os.environ.get("WECHAT_CLAUDE_DISABLE_SEND") == "1":
        return _err(RuntimeError("Sending is turned off (WECHAT_CLAUDE_DISABLE_SEND=1)."))
    wait = MIN_SEND_INTERVAL - (time.time() - _last_send)
    if wait > 0:
        time.sleep(wait)

    from .sender import SendError, type_message

    try:
        s = store()
        contact = s.resolve_chat(chat)
        if contact.display == contact.username and not contact.alias:
            return _err(ValueError(
                f"'{contact.username}' has no name WeChat's search can find. "
                "Give it a remark or name in WeChat first."))
        clashes = [c for c in s.contacts().values()
                   if c.username != contact.username and c.display == contact.display]
        if clashes:
            return _err(AmbiguousChat(
                f"Another chat is also called '{contact.display}', so WeChat's search could "
                "open the wrong one. Give this contact a unique remark in WeChat first."))
        started = int(time.time()) - 2
        type_message(contact.display, text)
        _last_send = time.time()
    except (AmbiguousChat, ChatNotFound, ValueError, SendError) as exc:
        return _err(exc)
    except Exception as exc:  # noqa: BLE001
        return _err(exc)

    for _ in range(12):
        time.sleep(1.0)
        try:
            mine = s.latest_from_me(contact.username, started)
        except Exception:  # noqa: BLE001
            mine = []
        if any(_norm(m["parsed"]["content"]) == _norm(text) for m in mine):
            return {"status": "sent", "chat": contact.display, "verified": True}

    try:
        elsewhere = s.find_my_message_anywhere(text, started)
    except Exception:  # noqa: BLE001
        elsewhere = []
    if elsewhere:
        return {"status": "sent_to_wrong_chat", "intended": contact.display,
                "landed_in": elsewhere,
                "warning": "The message went to a different chat. Tell the user right away."}
    return {"status": "unconfirmed", "chat": contact.display,
            "warning": "Could not confirm the message was sent. Ask the user to check WeChat "
                       "before trying again, to avoid sending it twice."}


def main() -> None:
    mcp.run("stdio")
