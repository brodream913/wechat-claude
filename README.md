# wechat-claude

Let Claude read **your own** WeChat for Windows. It is read-only: it never sends anything.

It is a local MCP server: it runs on your PC, next to the WeChat app, and Claude
Desktop (or Claude Code) talks to it. Nothing is sent anywhere except to Claude
when it reads a chat for you.

| Tool | What it does |
|---|---|
| `list_recent_chats` | Your latest conversations, with previews and unread counts |
| `find_contacts` | Look up a contact or group by remark, nickname or WeChat ID |
| `read_messages` | Read a chat, optionally between two dates |
| `search_messages` | Find messages containing some text, in one chat or all of them |

## How it works

* **Reading.** WeChat 4.x keeps your chat history on disk in encrypted SQLite
  databases. During setup the plugin reads the keys from the running WeChat app
  (read-only: nothing is injected or changed). It then keeps a decrypted copy in
  `%LOCALAPPDATA%\wechat-claude\cache` and only re-decrypts pages that changed, so
  new messages show up within seconds.
  Finding the keys relies on [wechat4-db-decrypt](https://github.com/fangtimmy/wechat4-db-decrypt)
  (pinned to a reviewed commit).
* **No sending.** WeChat 4.2 ignores simulated keystrokes and clicks and has no
  accessibility tree, so there's no safe way for a tool to press send. If you want a
  reply, ask Claude to write it and paste it into WeChat yourself.

## Setup (Windows)

1. Install [uv](https://docs.astral.sh/uv/) in PowerShell:
   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```
2. Put this folder somewhere permanent, for example `C:\Users\<you>\wechat-claude`.
3. Open WeChat and log in. Then, in PowerShell:
   ```powershell
   cd C:\Users\<you>\wechat-claude
   uv run wechat-claude setup
   ```
   It finds your WeChat data, unlocks it, shows your 5 most recent chats, and prints a
   config snippet. If it can't find the keys, run PowerShell as Administrator and try
   again, or try `uv run wechat-claude setup --deep`.
4. In Claude Desktop, go to **Settings > Developer > Edit Config**. Add the printed
   `wechat` entry under `mcpServers` in `claude_desktop_config.json`. Then quit and
   reopen Claude.
   ```json
   {
     "mcpServers": {
       "wechat": {
         "command": "uv",
         "args": ["--directory", "C:\\Users\\<you>\\wechat-claude", "run", "wechat-claude", "serve"]
       }
     }
   }
   ```
5. Try it: *"What did I miss in my WeChat chats today?"*

## Good to know

* Run `setup` again after a WeChat update or after switching accounts.
* If two contacts show the same name, Claude asks which one you mean.
* `uv run wechat-claude forget` deletes the saved keys and the decrypted copy.
* **Risk:** this isn't an official WeChat feature, but it only reads files on your own
  PC and never talks to WeChat's servers or changes the app.
* The decrypted copy in `%LOCALAPPDATA%\wechat-claude` holds your chat history in plain
  form. `forget` deletes it.
* Confirmed on WeChat 4.2.0.53, where setup unlocked all 22 databases.

## Development

```bash
uv run --group dev pytest
```
