"""MCP server that lets Claude read your WeChat messages (read-only)."""
from __future__ import annotations

import threading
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
- Read-only: these tools can't send messages. If the user wants to reply, write the text
  for them to paste into WeChat themselves.
"""

mcp = MCPServer("wechat", instructions=INSTRUCTIONS)

_store: WeChatStore | None = None
_store_lock = threading.Lock()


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


def main() -> None:
    mcp.run("stdio")
