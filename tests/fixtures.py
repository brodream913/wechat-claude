"""Build fake WeChat 4.x databases, encrypted the way WeChat does (SQLCipher 4).

No real data: every contact and message here is made up.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import os
import sqlite3
import struct
import sys
from pathlib import Path

import zstandard
from Crypto.Cipher import AES

from wechat_claude.cache import HMAC_SZ, PAGE_SZ, RESERVE_SZ, SALT_SZ, derive_mac_key

ME = "wxid_me"
ALICE = "wxid_alice"
BOB = "wxid_bob"
BOB2 = "wxid_bob2"
GROUP = "123@chatroom"
BASE = 1_765_000_000

KEYS = {
    "contact/contact.db": (bytes(range(32)), bytes(range(100, 116))),
    "session/session.db": (bytes(range(1, 33)), bytes(range(120, 136))),
    "message/message_0.db": (bytes(range(2, 34)), bytes(range(140, 156))),
}


def msg_table(u: str) -> str:
    return "Msg_" + hashlib.md5(u.encode()).hexdigest()


def _sqlite_lib() -> str:
    found = ctypes.util.find_library("sqlite3")
    if found:
        return found
    # Windows: Python ships sqlite3.dll in its DLLs folder, which isn't on PATH.
    for base in (sys.base_prefix, sys.prefix, os.path.dirname(sys.executable)):
        candidate = os.path.join(base, "DLLs", "sqlite3.dll")
        if os.path.exists(candidate):
            return candidate
    raise RuntimeError("sqlite3 library not found")


def _sqlite_with_reserve(path: Path, statements: list[tuple[str, tuple]]) -> None:
    """Create a SQLite file whose pages keep 80 bytes free, like SQLCipher."""
    lib = ctypes.CDLL(_sqlite_lib())
    lib.sqlite3_open.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
    lib.sqlite3_file_control.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int,
                                         ctypes.c_void_p]
    lib.sqlite3_exec.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p,
                                 ctypes.c_void_p, ctypes.c_void_p]
    lib.sqlite3_close.argtypes = [ctypes.c_void_p]
    db = ctypes.c_void_p()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    assert lib.sqlite3_open(str(path).encode(), ctypes.byref(db)) == 0
    lib.sqlite3_exec(db, b"PRAGMA page_size=4096; PRAGMA journal_mode=DELETE;", None, None, None)
    reserve = ctypes.c_int(RESERVE_SZ)
    lib.sqlite3_file_control(db, b"main", 38, ctypes.byref(reserve))  # FCNTL_RESERVE_BYTES
    lib.sqlite3_exec(db, b"CREATE TABLE _init(x)", None, None, None)
    lib.sqlite3_close(db)
    conn = sqlite3.connect(path)
    for sql, params in statements:
        if params and isinstance(params[0], tuple):
            conn.executemany(sql, params)
        else:
            conn.execute(sql, params)
    conn.commit()
    conn.close()
    check = sqlite3.connect(path)
    try:
        assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        check.close()  # Windows can't replace a file that is still open


def encrypt(plain: Path, out: Path, key: bytes, salt: bytes) -> None:
    data = plain.read_bytes()
    assert data[20] == RESERVE_SZ, "plain DB must reserve 80 bytes per page"
    mac_key = derive_mac_key(key, salt)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        for off in range(0, len(data), PAGE_SZ):
            pgno = off // PAGE_SZ + 1
            page = data[off:off + PAGE_SZ]
            iv = hashlib.sha256(salt + struct.pack("<I", pgno) + page).digest()[:16]
            start = SALT_SZ if pgno == 1 else 0
            ct = AES.new(key, AES.MODE_CBC, iv).encrypt(page[start:PAGE_SZ - RESERVE_SZ])
            body = (salt if pgno == 1 else b"") + ct + iv
            import hmac as _h
            d = _h.new(mac_key, body[start:], hashlib.sha512)
            d.update(struct.pack("<I", pgno))
            f.write(body + b"\x00" * (RESERVE_SZ - 16 - HMAC_SZ) + d.digest())


def build(plain_root: Path, enc_root: Path, extra_messages: list[tuple] = ()) -> dict[str, bytes]:
    contact_rows = (
        (ME, "Yu", "", "me_alias"),
        (ALICE, "Alice W", "Alice", "alice88"),
        (BOB, "Bob", "", ""),
        (BOB2, "Bob", "", ""),
        (GROUP, "Hiking Club", "", ""),
    )
    _sqlite_with_reserve(plain_root / "contact/contact.db", [
        ("CREATE TABLE contact (id INTEGER PRIMARY KEY, username TEXT, nick_name TEXT, "
         "remark TEXT, alias TEXT)", ()),
        ("INSERT INTO contact(username, nick_name, remark, alias) VALUES (?,?,?,?)", contact_rows),
    ])
    _sqlite_with_reserve(plain_root / "session/session.db", [
        ("CREATE TABLE SessionTable (username TEXT, summary TEXT, last_timestamp INTEGER, "
         "unread_count INTEGER, sort_timestamp INTEGER)", ()),
        ("INSERT INTO SessionTable VALUES (?,?,?,?,?)", (
            (ALICE, "see you at 7", BASE + 30, 0, BASE + 30),
            (GROUP, "Alice: trail is muddy", BASE + 50, 3, BASE + 50),
        )),
    ])
    link = ('<msg><appmsg><title>Trail map</title><type>5</type>'
            '<url>https://example.com/map</url></appmsg></msg>').encode()
    msgs = {
        ALICE: [
            (1, 1, BASE + 10, 1, 2, "dinner tomorrow?".encode(), 0),
            (2, 1, BASE + 20, 2, 1, "yes! where?".encode(), 0),
            (3, 1, BASE + 30, 3, 2, zstandard.ZstdCompressor().compress("see you at 7".encode()), 4),
        ],
        GROUP: [
            (1, (5 << 32) | 49, BASE + 40, 1, 2, (f"{ALICE}:\n").encode() + link, 0),
            (2, 1, BASE + 45, 2, 1, f"{ME}:\nlooks great".encode(), 0),
            (3, 1, BASE + 50, 3, 2, f"{ALICE}:\ntrail is muddy".encode(), 0),
        ],
        BOB: [
            (1, 1, BASE + 5, 1, 1, "hey bob".encode(), 0),
        ],
    }
    for username, row in extra_messages:
        msgs.setdefault(username, []).append(row)
    stmts = [
        ("CREATE TABLE Name2Id (user_name TEXT, is_group INTEGER)", ()),
        ("INSERT INTO Name2Id(rowid, user_name, is_group) VALUES (?,?,?)",
         ((1, ME, 0), (2, ALICE, 0), (3, BOB, 0))),
    ]
    for username, rows in msgs.items():
        t = msg_table(username)
        stmts.append((f"CREATE TABLE {t} (local_id INTEGER PRIMARY KEY, local_type INTEGER, "
                      "create_time INTEGER, sort_seq INTEGER, real_sender_id INTEGER, "
                      "message_content BLOB, WCDB_CT_message_content INTEGER)", ()))
        stmts.append((f"INSERT INTO {t} VALUES (?,?,?,?,?,?,?)", tuple(rows)))
    _sqlite_with_reserve(plain_root / "message/message_0.db", stmts)

    for rel, (key, salt) in KEYS.items():
        encrypt(plain_root / rel, enc_root / rel, key, salt)
    return {rel: key for rel, (key, _salt) in KEYS.items()}
