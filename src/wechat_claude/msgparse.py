"""Turn a raw WeChat 4.x message row into readable text."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import zstandard

BASE_TYPES = {
    1: "text", 3: "image", 34: "voice", 42: "contact card", 43: "video", 47: "sticker",
    48: "location", 49: "app message", 50: "call", 10000: "system", 10002: "recall",
}
APP_TYPES = {
    1: "link", 3: "music", 4: "link", 5: "article", 6: "file", 8: "sticker",
    19: "chat history", 33: "mini program", 36: "mini program", 40: "chat history",
    51: "channels video", 57: "reply", 62: "pat", 74: "file", 2000: "transfer",
    2001: "red packet",
}

_ROOM_PREFIX = re.compile(r"^[A-Za-z0-9_.+\-@]{1,128}:\r?\n")
_TAG = re.compile(r"<[^>]+>")
_zstd = zstandard.ZstdDecompressor()


def decode_content(raw, ct) -> str:
    if raw is None:
        return ""
    if isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
        if ct == 4 or data[:4] == b"\x28\xb5\x2f\xfd":
            try:
                data = _zstd.decompressobj().decompress(data)
            except zstandard.ZstdError:
                return ""
        return data.decode("utf-8", errors="replace")
    return str(raw)


def split_group_sender(text: str) -> tuple[str, str]:
    """Group messages start with 'wxid:\\n'. Returns (sender or '', body)."""
    m = _ROOM_PREFIX.match(text)
    if m:
        return m.group(0).split(":")[0], text[m.end():]
    return "", text


def _xml(text: str):
    text = text.strip()
    if not text.startswith("<"):
        start = text.find("<msg")
        if start < 0:
            return None
        text = text[start:]
    text = re.sub(r"^<\?xml[^>]*\?>", "", text)
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        return None


def _app_text(sub: int, body: str) -> str:
    root = _xml(body)
    app = root.find("appmsg") if root is not None else None
    if app is None:
        m = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", body, re.S)
        return m.group(1).strip() if m else ""
    title = (app.findtext("title") or "").strip()
    des = (app.findtext("des") or "").strip()
    url = (app.findtext("url") or "").strip()
    if sub == 57:
        ref = app.find("refermsg")
        quoted = ""
        if ref is not None:
            who = (ref.findtext("displayname") or "").strip()
            content = (ref.findtext("content") or "").strip()
            if content.startswith("<"):
                inner = _xml(content)
                inner_app = inner.find("appmsg") if inner is not None else None
                content = (inner_app.findtext("title") if inner_app is not None else "") or "[media]"
            quoted = f' (replying to {who}: "{content[:80]}")' if who or content else ""
        return title + quoted
    if sub in (6, 74):
        return f"[file] {title}"
    if sub in (2000, 2001):
        return f"[{APP_TYPES[sub]}] {title or des}".strip()
    parts = [p for p in (title, des if des != title else "", url) if p]
    return " | ".join(parts)


def _system_text(body: str) -> str:
    root = _xml(body)
    if root is not None:
        for tag in ("content", "replacemsg"):
            found = root.find(f".//{tag}")
            if found is not None and (found.text or "").strip():
                return _TAG.sub("", found.text).strip()
        return _TAG.sub("", ET.tostring(root, encoding="unicode", method="text")).strip()
    return _TAG.sub("", body).strip()


def parse_message(local_type: int, raw, ct, is_chatroom: bool = False) -> dict:
    """Returns {base, sub, type_name, content, group_sender}."""
    base, sub = local_type & 0xFFFFFFFF, local_type >> 32
    text = decode_content(raw, ct)
    group_sender = ""
    if is_chatroom:
        group_sender, text = split_group_sender(text)
    if base == 49:
        type_name = APP_TYPES.get(sub, "app message")
        content = _app_text(sub, text)
    else:
        type_name = BASE_TYPES.get(base, f"type {base}")
        if base == 1:
            content = text
        elif base in (10000, 10002):
            content = _system_text(text)
        elif base == 48:
            root = _xml(text)
            loc = root.find("location") if root is not None else None
            content = (loc.get("poiname") or loc.get("label") or "") if loc is not None else ""
        else:
            content = ""
    content = (content or "").strip()
    return {"base": base, "sub": sub, "type_name": type_name,
            "content": content or f"[{type_name}]", "group_sender": group_sender}
