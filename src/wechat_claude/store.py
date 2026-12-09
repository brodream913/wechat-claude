"""Read-only queries over the decrypted WeChat 4.x databases."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .cache import DecryptedDB
from .config import Settings, cache_dir
from .msgparse import parse_message

_MSG_DB = re.compile(r"^message/message_\d+\.db$")


@dataclass(frozen=True)
class Contact:
    username: str
    nick_name: str
    remark: str
    alias: str

    @property
    def display(self) -> str:
        return (self.remark or self.nick_name or self.username).strip() or self.username

    @property
    def is_group(self) -> bool:
        return self.username.endswith("@chatroom")

    def as_dict(self) -> dict:
        out = {"name": self.display, "id": self.username,
               "type": "group" if self.is_group else "contact"}
        if self.remark and self.nick_name and self.remark != self.nick_name:
            out["nickname"] = self.nick_name
        if self.alias:
            out["wechat_id"] = self.alias
        return out


class AmbiguousChat(ValueError):
    pass


class ChatNotFound(ValueError):
    pass


def msg_table(username: str) -> str:
    return "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()


def _fmt_time(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


class WeChatStore:
    def __init__(self, settings: Settings, cache_root: Path | None = None):
        self.settings = settings
        root = cache_root or cache_dir()
        self._dbs = {
            rel: DecryptedDB(settings.db_dir / rel, key, root / rel)
            for rel, key in settings.keys.items()
        }
        self._contacts: dict[str, Contact] | None = None
        self._contacts_stamp: float = -1

    # ------------------------------------------------------------ plumbing
    def _db(self, rel: str) -> Path | None:
        db = self._dbs.get(rel)
        return db.refresh() if db else None

    def _message_dbs(self) -> list[Path]:
        rels = sorted((r for r in self._dbs if _MSG_DB.match(r)),
                      key=lambda r: int(re.search(r"(\d+)\.db$", r).group(1)))
        return [p for p in (self._db(r) for r in rels) if p]

    # ------------------------------------------------------------ contacts
    def contacts(self) -> dict[str, Contact]:
        path = self._db("contact/contact.db")
        if path is None:
            return {}
        stamp = path.stat().st_mtime
        if self._contacts is not None and stamp == self._contacts_stamp:
            return self._contacts
        conn = _connect(path)
        try:
            cols = _columns(conn, "contact")
            pick = [c if c in cols else f"'' AS {c}" for c in
                    ("username", "nick_name", "remark", "alias")]
            rows = conn.execute(f"SELECT {', '.join(pick)} FROM contact").fetchall()
        finally:
            conn.close()
        self._contacts = {
            r["username"]: Contact(r["username"], r["nick_name"] or "",
                                   r["remark"] or "", r["alias"] or "")
            for r in rows if r["username"]
        }
        self._contacts_stamp = stamp
        return self._contacts

    def display_name(self, username: str) -> str:
        if username == self.settings.my_wxid:
            return "me"
        c = self.contacts().get(username)
        return c.display if c else username

    def find_contacts(self, query: str, limit: int = 20) -> list[Contact]:
        q = query.strip().lower()
        if not q:
            return []
        exact, partial = [], []
        for c in self.contacts().values():
            fields = [c.username, c.nick_name, c.remark, c.alias]
            if any(f.lower() == q for f in fields if f):
                exact.append(c)
            elif any(q in f.lower() for f in fields if f):
                partial.append(c)
        partial.sort(key=lambda c: (c.username.startswith("gh_"), len(c.display)))
        return (exact + partial)[:limit]

    def resolve_chat(self, chat: str) -> Contact:
        """Turn a name, remark, WeChat ID or wxid into exactly one chat."""
        contacts = self.contacts()
        if chat in contacts:
            return contacts[chat]
        q = chat.strip().lower()
        exact = [c for c in contacts.values()
                 if q in {f.lower() for f in (c.remark, c.nick_name, c.alias) if f}]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            by_remark = [c for c in exact if c.remark.lower() == q]
            if len(by_remark) == 1:
                return by_remark[0]
            raise AmbiguousChat(
                f"'{chat}' matches {len(exact)} chats: "
                + "; ".join(f"{c.display} (id {c.username})" for c in exact[:10])
                + ". Use the id instead.")
        partial = self.find_contacts(chat, limit=10)
        if len(partial) == 1:
            return partial[0]
        if partial:
            raise AmbiguousChat(
                f"No exact match for '{chat}'. Close matches: "
                + "; ".join(f"{c.display} (id {c.username})" for c in partial)
                + ". Use the exact name or id.")
        raise ChatNotFound(f"No contact or group matches '{chat}'.")

    def confirm_my_wxid(self, guess: str) -> str:
        """Check the account id taken from the folder name; else use the top sender."""
        counts: dict[str, int] = {}
        for path in self._message_dbs():
            conn = _connect(path)
            try:
                names = {r[0] for r in conn.execute("SELECT user_name FROM Name2Id")}
                if guess in names:
                    return guess
                name2id = dict(conn.execute("SELECT rowid, user_name FROM Name2Id"))
                tables = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")]
                for table in tables[:200]:
                    for (sid,) in conn.execute(f"SELECT DISTINCT real_sender_id FROM {table}"):
                        user = name2id.get(sid)
                        if user:
                            counts[user] = counts.get(user, 0) + 1
            except sqlite3.Error:
                continue
            finally:
                conn.close()
        return max(counts, key=counts.get) if counts else guess

    # ------------------------------------------------------------ sessions
    def recent_chats(self, limit: int = 20, unread_only: bool = False) -> list[dict]:
        path = self._db("session/session.db")
        if path is None:
            return []
        conn = _connect(path)
        try:
            cols = _columns(conn, "SessionTable")
            want = ["username", "summary", "last_timestamp", "unread_count",
                    "sort_timestamp", "last_sender_display_name"]
            pick = [c if c in cols else f"NULL AS {c}" for c in want]
            order = "sort_timestamp" if "sort_timestamp" in cols else "last_timestamp"
            where = "WHERE unread_count > 0" if unread_only and "unread_count" in cols else ""
            rows = conn.execute(
                f"SELECT {', '.join(pick)} FROM SessionTable {where} "
                f"ORDER BY {order} DESC LIMIT ?", (limit * 2,)).fetchall()
        finally:
            conn.close()
        out = []
        for r in rows:
            username = r["username"] or ""
            if not username or username.startswith("@") or username.endswith("@placeholder_foldgroup"):
                continue
            item = {"chat": self.display_name(username), "id": username,
                    "type": "group" if username.endswith("@chatroom") else "contact"}
            if r["last_timestamp"]:
                item["last_message_at"] = _fmt_time(int(r["last_timestamp"]))
            if r["summary"]:
                summary = r["summary"] if isinstance(r["summary"], str) else ""
                item["last_message"] = summary[:200]
            if r["unread_count"]:
                item["unread"] = int(r["unread_count"])
            out.append(item)
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------ messages
    def _rows(self, username: str, where: str = "", params: tuple = (),
              order: str = "DESC", limit: int | None = None) -> list[dict]:
        table = msg_table(username)
        is_group = username.endswith("@chatroom")
        results: list[dict] = []
        for path in self._message_dbs():
            conn = _connect(path)
            try:
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                    (table,)).fetchone():
                    continue
                try:
                    name2id = dict(conn.execute("SELECT rowid, user_name FROM Name2Id"))
                except sqlite3.Error:
                    name2id = {}
                cols = _columns(conn, table)
                ct = "WCDB_CT_message_content" if "WCDB_CT_message_content" in cols else "0"
                sql = (f"SELECT local_id, local_type, create_time, sort_seq, real_sender_id, "
                       f"message_content, {ct} AS ct FROM {table} {where} "
                       f"ORDER BY create_time {order}, sort_seq {order}")
                if limit:
                    sql += f" LIMIT {int(limit)}"
                for r in conn.execute(sql, params):
                    parsed = parse_message(int(r["local_type"] or 0), r["message_content"],
                                           r["ct"], is_chatroom=is_group)
                    sender = name2id.get(r["real_sender_id"]) or parsed["group_sender"]
                    results.append({
                        "ts": int(r["create_time"] or 0),
                        "seq": int(r["sort_seq"] or 0),
                        "sender_id": sender,
                        "parsed": parsed,
                    })
            finally:
                conn.close()
        results.sort(key=lambda m: (m["ts"], m["seq"]), reverse=(order == "DESC"))
        return results[:limit] if limit else results

    def _present(self, raw: dict, chat: Contact | None = None) -> dict:
        p = raw["parsed"]
        sender = raw["sender_id"]
        from_me = bool(sender) and sender == self.settings.my_wxid
        if from_me:
            who = "me"
        elif sender:
            who = self.display_name(sender)
        else:
            who = chat.display if chat and not chat.is_group else "system"
        out = {"time": _fmt_time(raw["ts"]), "from": who, "text": p["content"]}
        if p["base"] != 1:
            out["kind"] = p["type_name"]
        if chat is not None:
            out["chat"] = chat.display
        return out

    def read_messages(self, chat: str, limit: int = 50, before: int | None = None,
                      after: int | None = None) -> tuple[Contact, list[dict]]:
        contact = self.resolve_chat(chat)
        clauses, params = ["create_time > 0"], []
        if before:
            clauses.append("create_time < ?")
            params.append(before)
        if after:
            clauses.append("create_time >= ?")
            params.append(after)
        rows = self._rows(contact.username, "WHERE " + " AND ".join(clauses),
                          tuple(params), "DESC", limit)
        rows.reverse()  # oldest first reads naturally
        return contact, [self._present(r) for r in rows]

    def _chat_usernames(self) -> list[str]:
        names = set(self.contacts())
        path = self._db("session/session.db")
        if path:
            conn = _connect(path)
            try:
                names.update(r[0] for r in conn.execute("SELECT username FROM SessionTable") if r[0])
            except sqlite3.Error:
                pass
            finally:
                conn.close()
        if self.settings.my_wxid:
            names.add(self.settings.my_wxid)
        return sorted(names)

    def search_messages(self, query: str, chat: str | None = None, days: int = 30,
                        limit: int = 50) -> list[dict]:
        q = query.strip().lower()
        if not q:
            return []
        since = int(time.time()) - days * 86400 if days else 0
        targets = [self.resolve_chat(chat)] if chat else None
        usernames = [t.username for t in targets] if targets else self._chat_usernames()
        by_table = {msg_table(u): u for u in usernames}
        hits: list[tuple[dict, str]] = []
        for path in self._message_dbs():
            conn = _connect(path)
            try:
                tables = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")]
            finally:
                conn.close()
            for table in tables:
                username = by_table.get(table)
                if username is None:
                    continue
                for raw in self._rows_from(path, table, username, since):
                    if q in raw["parsed"]["content"].lower():
                        hits.append((raw, username))
        hits.sort(key=lambda h: (h[0]["ts"], h[0]["seq"]), reverse=True)
        contacts = self.contacts()
        out = []
        for raw, username in hits[:limit]:
            chat_contact = contacts.get(username) or Contact(username, "", "", "")
            out.append(self._present(raw, chat_contact))
        return out

    def _rows_from(self, path: Path, table: str, username: str, since: int) -> list[dict]:
        conn = _connect(path)
        try:
            try:
                name2id = dict(conn.execute("SELECT rowid, user_name FROM Name2Id"))
            except sqlite3.Error:
                name2id = {}
            cols = _columns(conn, table)
            ct = "WCDB_CT_message_content" if "WCDB_CT_message_content" in cols else "0"
            rows = conn.execute(
                f"SELECT local_type, create_time, sort_seq, real_sender_id, message_content, "
                f"{ct} AS ct FROM {table} WHERE create_time >= ?", (since,)).fetchall()
        finally:
            conn.close()
        is_group = username.endswith("@chatroom")
        out = []
        for r in rows:
            parsed = parse_message(int(r["local_type"] or 0), r["message_content"],
                                   r["ct"], is_chatroom=is_group)
            out.append({
                "ts": int(r["create_time"] or 0), "seq": int(r["sort_seq"] or 0),
                "sender_id": name2id.get(r["real_sender_id"]) or parsed["group_sender"],
                "parsed": parsed,
            })
        return out

    def latest_from_me(self, username: str, since: int) -> list[dict]:
        """My own messages in a chat since a timestamp (used to confirm a send)."""
        rows = self._rows(username, "WHERE create_time >= ?", (since,), "DESC", 20)
        return [r for r in rows if r["sender_id"] == self.settings.my_wxid]

    def find_my_message_anywhere(self, text: str, since: int) -> list[str]:
        """Chats where I sent ``text`` since ``since`` (to spot a misdirected send)."""
        found = []
        by_table = {msg_table(u): u for u in self._chat_usernames()}
        for path in self._message_dbs():
            conn = _connect(path)
            try:
                tables = [r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'")]
            finally:
                conn.close()
            for table in tables:
                username = by_table.get(table)
                if not username:
                    continue
                for raw in self._rows_from(path, table, username, since):
                    if (raw["sender_id"] == self.settings.my_wxid
                            and " ".join(raw["parsed"]["content"].split()) == " ".join(text.split())):
                        found.append(self.display_name(username))
        return found
