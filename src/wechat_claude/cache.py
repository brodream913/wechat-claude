"""Incrementally decrypted copies of WeChat 4.x SQLCipher databases.

WeChat 4.x keeps every database encrypted with SQLCipher 4 (AES-256-CBC,
HMAC-SHA512, 4096-byte pages, 80 reserved bytes).  Re-decrypting a large
``message_0.db`` on every tool call would be slow, so each encrypted page's
stored HMAC is remembered and only pages whose HMAC changed are decrypted
again.  Frames still sitting in the ``-wal`` file are applied on top, so the
newest messages are visible without waiting for WeChat to checkpoint.

The original WeChat files are only ever opened for reading.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import struct
import threading
from dataclasses import dataclass
from pathlib import Path

from Crypto.Cipher import AES

PAGE_SZ = 4096
SALT_SZ = 16
IV_SZ = 16
HMAC_SZ = 64
RESERVE_SZ = 80
TAG_SZ = 16  # tail of the stored HMAC, used to spot changed pages
SQLITE_HDR = b"SQLite format 3\x00"
_DIRTY = b"\x00" * TAG_SZ


class WrongKeyError(RuntimeError):
    """The key does not open this database (HMAC of page 1 does not match)."""


def derive_mac_key(enc_key: bytes, salt: bytes) -> bytes:
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=32)


def page_hmac_ok(mac_key: bytes, page: bytes, pgno: int) -> bool:
    start = SALT_SZ if pgno == 1 else 0
    digest = hmac.new(mac_key, page[start:PAGE_SZ - RESERVE_SZ + IV_SZ], hashlib.sha512)
    digest.update(struct.pack("<I", pgno))
    return hmac.compare_digest(digest.digest(), page[PAGE_SZ - HMAC_SZ:PAGE_SZ])


def decrypt_page(enc_key: bytes, page: bytes, pgno: int) -> bytes:
    iv = page[PAGE_SZ - RESERVE_SZ:PAGE_SZ - RESERVE_SZ + IV_SZ]
    cipher = AES.new(enc_key, AES.MODE_CBC, iv)
    if pgno == 1:
        body = cipher.decrypt(page[SALT_SZ:PAGE_SZ - RESERVE_SZ])
        return SQLITE_HDR + body + b"\x00" * RESERVE_SZ
    return cipher.decrypt(page[:PAGE_SZ - RESERVE_SZ]) + b"\x00" * RESERVE_SZ


def _wal_cksum(s1: int, s2: int, data: bytes, big_endian: bool) -> tuple[int, int]:
    fmt = (">%dI" if big_endian else "<%dI") % (len(data) // 4)
    words = struct.unpack(fmt, data)
    for i in range(0, len(words), 2):
        s1 = (s1 + words[i] + s2) & 0xFFFFFFFF
        s2 = (s2 + words[i + 1] + s1) & 0xFFFFFFFF
    return s1, s2


def read_wal_frames(wal_path: Path) -> tuple[dict[int, bytes], int]:
    """Committed frames of a SQLite WAL file: ({pgno: page}, db size in pages)."""
    try:
        wal = wal_path.read_bytes()
    except OSError:
        return {}, 0
    if len(wal) < 32 + 24 + PAGE_SZ:
        return {}, 0
    magic, _ver, page_sz, _ckpt, salt1, salt2, hc1, hc2 = struct.unpack(">8I", wal[:32])
    big_endian = bool(magic & 1)
    if page_sz != PAGE_SZ or _wal_cksum(0, 0, wal[:24], big_endian) != (hc1, hc2):
        return {}, 0
    frames: dict[int, bytes] = {}
    pending: list[tuple[int, bytes]] = []
    commit_size = 0
    s1, s2 = hc1, hc2
    off = 32
    while off + 24 + PAGE_SZ <= len(wal):
        pgno, dbsz, fs1, fs2, fc1, fc2 = struct.unpack(">6I", wal[off:off + 24])
        if (fs1, fs2) != (salt1, salt2):
            break
        page = wal[off + 24:off + 24 + PAGE_SZ]
        s1, s2 = _wal_cksum(s1, s2, wal[off:off + 8], big_endian)
        s1, s2 = _wal_cksum(s1, s2, page, big_endian)
        if (s1, s2) != (fc1, fc2):
            break
        pending.append((pgno, page))
        if dbsz > 0:
            frames.update(pending)
            commit_size = dbsz
            pending = []
        off += 24 + PAGE_SZ
    return frames, commit_size


@dataclass
class _Stamp:
    db: tuple[int, int]
    wal: tuple[int, int]


def _stat(path: Path) -> tuple[int, int]:
    try:
        st = path.stat()
        return st.st_size, st.st_mtime_ns
    except OSError:
        return 0, 0


class DecryptedDB:
    """A plaintext SQLite copy of one encrypted WeChat database."""

    def __init__(self, src: Path, enc_key: bytes, out: Path):
        self.src = Path(src)
        self.wal = Path(str(src) + "-wal")
        self.key = enc_key
        self.out = Path(out)
        self.tags_path = Path(str(out) + ".tags")
        self._stamp: _Stamp | None = None
        self._lock = threading.Lock()
        self._mac_key: bytes | None = None

    def refresh(self) -> Path:
        """Bring the plaintext copy up to date and return its path."""
        with self._lock:
            stamp = _Stamp(_stat(self.src), _stat(self.wal))
            if stamp == self._stamp and self.out.exists():
                return self.out
            self._sync()
            self._stamp = stamp
            return self.out

    def _sync(self) -> None:
        self.out.parent.mkdir(parents=True, exist_ok=True)
        tags = bytearray()
        if self.out.exists() and self.tags_path.exists():
            tags = bytearray(self.tags_path.read_bytes())
        else:
            self.out.write_bytes(b"")

        with open(self.src, "rb") as fin, open(self.out, "r+b") as fout:
            page1 = fin.read(PAGE_SZ)
            if len(page1) < PAGE_SZ:
                raise WrongKeyError(f"{self.src} is too small to be a database")
            mac_key = derive_mac_key(self.key, page1[:SALT_SZ])
            if not page_hmac_ok(mac_key, page1, 1):
                raise WrongKeyError(
                    f"The saved key no longer opens {self.src.name}. "
                    "Run `wechat-claude setup` again while WeChat is open.")
            self._mac_key = mac_key
            fin.seek(0)
            pgno = 0
            while True:
                page = fin.read(PAGE_SZ)
                if not page:
                    break
                pgno += 1
                if len(page) < PAGE_SZ:
                    page = page + b"\x00" * (PAGE_SZ - len(page))
                tag = page[-TAG_SZ:]
                start = (pgno - 1) * TAG_SZ
                if tags[start:start + TAG_SZ] == tag:
                    continue
                if len(tags) < start + TAG_SZ:
                    tags.extend(_DIRTY * ((start + TAG_SZ - len(tags)) // TAG_SZ))
                if not page_hmac_ok(mac_key, page, pgno):
                    # Torn read while WeChat was writing: try again next refresh.
                    tags[start:start + TAG_SZ] = _DIRTY
                    if fout.seek(0, os.SEEK_END) < pgno * PAGE_SZ:
                        fout.seek((pgno - 1) * PAGE_SZ)
                        fout.write(b"\x00" * PAGE_SZ)
                    continue
                fout.seek((pgno - 1) * PAGE_SZ)
                fout.write(decrypt_page(self.key, page, pgno))
                tags[start:start + TAG_SZ] = tag
            del tags[pgno * TAG_SZ:]
            fout.truncate(pgno * PAGE_SZ)

            frames, commit_size = read_wal_frames(self.wal)
            for wal_pgno, page in sorted(frames.items()):
                if not page_hmac_ok(mac_key, page, wal_pgno):
                    continue
                fout.seek((wal_pgno - 1) * PAGE_SZ)
                fout.write(decrypt_page(self.key, page, wal_pgno))
                start = (wal_pgno - 1) * TAG_SZ
                if len(tags) < start + TAG_SZ:
                    tags.extend(_DIRTY * ((start + TAG_SZ - len(tags)) // TAG_SZ))
                # The main file still holds an older version of this page.
                tags[start:start + TAG_SZ] = _DIRTY
            if commit_size:
                fout.truncate(commit_size * PAGE_SZ)
                del tags[commit_size * TAG_SZ:]
        self.tags_path.write_bytes(bytes(tags))
