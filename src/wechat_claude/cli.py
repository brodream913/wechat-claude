"""Command line: `wechat-claude setup`, `wechat-claude doctor`, `wechat-claude serve`."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .config import Settings, app_dir, cache_dir, config_path, wxid_from_db_dir

REQUIRED = ("contact/contact.db", "session/session.db", "message/message_0.db")


def _pick_db_dir(explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit)
        if not path.is_dir():
            sys.exit(f"Folder not found: {path}")
        return path
    from wxexport.win.config import account_label, find_db_dirs
    dirs = find_db_dirs()
    if not dirs:
        sys.exit("Could not find WeChat's data folder. Log in to WeChat once, or pass "
                 "--db-dir <...\\xwechat_files\\<account>\\db_storage>.")
    if len(dirs) > 1:
        print("Found several WeChat accounts; using the most recently used one:")
        for d in dirs:
            print(f"  {account_label(d)}  {d}")
        print("Pass --db-dir to choose another.")
    return dirs[0]


def cmd_setup(args: argparse.Namespace) -> None:
    if sys.platform != "win32":
        sys.exit("Setup reads keys from the running WeChat app, so it only works on Windows.")
    from wxexport.win.config import detect_install
    from wxexport.win.keyscan import hunt

    db_dir = _pick_db_dir(args.db_dir)
    install = detect_install()
    version = install.version if install else ""
    print(f"WeChat {version or '(version unknown)'}; data: {db_dir}")
    print("Looking for the database keys in the running WeChat (read-only)...")
    result = hunt(db_dir, version=version, deep=args.deep, log=print)
    keys = {rel: bytes.fromhex(info["enc_key"]) for rel, info in result.mapping.items()}
    missing_required = [r for r in REQUIRED if r not in keys]
    if missing_required:
        print()
        print("Could not unlock: " + ", ".join(missing_required))
        print("Make sure WeChat is open and logged in, then try again. If it still fails, "
              "run this terminal as Administrator, or try `wechat-claude setup --deep`.")
        print(f"(WeChat {version} may be newer than the key finder supports.)")
        sys.exit(1)

    settings = Settings(db_dir=db_dir, my_wxid=wxid_from_db_dir(db_dir), keys=keys,
                        wechat_version=version)
    from .store import WeChatStore
    settings.my_wxid = WeChatStore(settings).confirm_my_wxid(settings.my_wxid)
    path = settings.save()
    if cache_dir().exists():
        shutil.rmtree(cache_dir(), ignore_errors=True)
    print(f"\nUnlocked {len(keys)} of {len(result.inventory.databases)} databases.")
    print(f"Saved to {path}")
    _doctor(settings)


def _doctor(settings: Settings) -> None:
    from .store import WeChatStore
    store = WeChatStore(settings)
    print("Decrypting a local copy (the first run can take a minute)...")
    contacts = store.contacts()
    me = contacts.get(settings.my_wxid)
    print(f"Account: {me.display if me else settings.my_wxid}; {len(contacts)} contacts and groups")
    chats = store.recent_chats(5)
    print("Most recent chats:")
    for c in chats:
        print(f"  {c.get('last_message_at', '')}  {c['chat']}")
    print("\nAll good. Add this to Claude Desktop's config, then restart Claude:")
    print(json.dumps(claude_config_snippet(), indent=2, ensure_ascii=False))


def claude_config_snippet() -> dict:
    project = Path(__file__).resolve().parents[2]
    return {"mcpServers": {"wechat": {
        "command": "uv",
        "args": ["--directory", str(project), "run", "wechat-claude", "serve"],
    }}}


def cmd_doctor(_args: argparse.Namespace) -> None:
    try:
        settings = Settings.load()
    except FileNotFoundError as exc:
        sys.exit(str(exc))
    _doctor(settings)


def cmd_serve(_args: argparse.Namespace) -> None:
    from .server import main
    main()


def cmd_send_test(args: argparse.Namespace) -> None:
    """Diagnose sending: show WeChat's windows, then go through the motions."""
    from .sender import describe_windows, type_message
    from .store import WeChatStore
    for w in describe_windows():
        print("window:", w)
    store = WeChatStore(Settings.load())
    contact = store.resolve_chat(args.chat)
    print(f"chat: {contact.username} -> searching for '{contact.display}'")
    type_message(contact.display, args.text, dry_run=not args.really_send)
    print("done" + ("" if args.really_send else " (dry run: nothing was sent)"))


def cmd_forget(_args: argparse.Namespace) -> None:
    shutil.rmtree(app_dir(), ignore_errors=True)
    print(f"Deleted saved keys and the decrypted copy in {app_dir()}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="wechat-claude")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup", help="find WeChat's data and unlock it (WeChat must be open)")
    p.add_argument("--db-dir", help="path to ...\\xwechat_files\\<account>\\db_storage")
    p.add_argument("--deep", action="store_true", help="also try the slow passphrase search")
    p.set_defaults(func=cmd_setup)
    sub.add_parser("doctor", help="check that reading works").set_defaults(func=cmd_doctor)
    sub.add_parser("serve", help="run the MCP server (Claude starts this)").set_defaults(func=cmd_serve)
    p = sub.add_parser("send-test", help="diagnose sending (dry run unless --really-send)")
    p.add_argument("chat")
    p.add_argument("--text", default="Test from Claude")
    p.add_argument("--really-send", action="store_true")
    p.set_defaults(func=cmd_send_test)
    sub.add_parser("forget", help="delete saved keys and decrypted data").set_defaults(func=cmd_forget)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
