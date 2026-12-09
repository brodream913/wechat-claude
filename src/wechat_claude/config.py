"""Where the plugin keeps its settings, keys and decrypted cache."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path


def app_dir() -> Path:
    override = os.environ.get("WECHAT_CLAUDE_HOME")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "wechat-claude"


def config_path() -> Path:
    return app_dir() / "config.json"


def cache_dir() -> Path:
    return app_dir() / "cache"


@dataclass
class Settings:
    db_dir: Path
    my_wxid: str
    keys: dict[str, bytes]  # db path relative to db_dir ("message/message_0.db") -> raw key
    wechat_version: str = ""

    @classmethod
    def load(cls) -> "Settings":
        path = config_path()
        if not path.exists():
            raise FileNotFoundError(
                "WeChat is not set up yet. Open WeChat, then run `wechat-claude setup` "
                "in a terminal.")
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            db_dir=Path(data["db_dir"]),
            my_wxid=data.get("my_wxid", ""),
            keys={rel: bytes.fromhex(k) for rel, k in data["keys"].items()},
            wechat_version=data.get("wechat_version", ""),
        )

    def save(self) -> Path:
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "db_dir": str(self.db_dir),
            "my_wxid": self.my_wxid,
            "wechat_version": self.wechat_version,
            "keys": {rel: key.hex() for rel, key in sorted(self.keys.items())},
        }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return path


_ACCOUNT_SUFFIX = re.compile(r"_[0-9a-zA-Z]{4}$")


def wxid_from_db_dir(db_dir: Path) -> str:
    """``...\\xwechat_files\\wxid_abc123_8f2e\\db_storage`` -> ``wxid_abc123``."""
    return _ACCOUNT_SUFFIX.sub("", Path(db_dir).parent.name)
