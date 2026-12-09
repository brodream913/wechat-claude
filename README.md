# wechat-claude

Let Claude read and send messages in **your own** WeChat for Windows.

It is a local MCP server: it runs on your PC, next to the WeChat app, and Claude
Desktop (or Claude Code) talks to it. Nothing is sent anywhere except to Claude
when it reads a chat for you.

| Tool | What it does |
|---|---|
| `list_recent_chats` | Your latest conversations, with previews and unread counts |
| `find_contacts` | Look up a contact or group by remark, nickname or WeChat ID |
| `read_messages` | Read a chat, optionally between two dates |
| `search_messages` | Find messages containing some text, in one chat or all of them |
| `send_message` | Send a text message as you, then check it landed in the right chat |

## How it works

* **Reading.** WeChat 4.x keeps your chat history on disk in encrypted SQLite
  databases. During setup the plugin reads the keys from the running WeChat app
  (read-only: nothing is injected or changed). It then keeps a decrypted copy in
  `%LOCALAPPDATA%\wechat-claude\cache` and only re-decrypts pages that changed, so
  new messages show up within seconds.
  Finding the keys relies on [wechat4-db-decrypt](https://github.com/fangtimmy/wechat4-db-decrypt)
  (pinned to a reviewed commit).
* **Sending.** It drives the real WeChat window the way you would: Ctrl+F, the
  contact's name, Enter, paste, Enter. Afterwards it reads WeChat's own database to
  confirm the message landed in the chat it meant. If it went somewhere else, Claude is
  told straight away.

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

Leave `send_message` set to **ask** in Claude's tool permissions (the default), so you
approve every message before it goes out.

## Good to know

* Run `setup` again after a WeChat update or after switching accounts.
* To send, WeChat must be open. Its window comes to the front for about 3 seconds, so
  don't type while that happens. Any unsent draft in that chat is replaced.
* If two contacts show the same name, the plugin won't send to either. Give one a
  unique remark in WeChat first.
* Set the environment variable `WECHAT_CLAUDE_DISABLE_SEND=1` in the Claude config
  (`"env": {...}`) to make the plugin read-only.
* `uv run wechat-claude forget` deletes the saved keys and the decrypted copy.
* **Risk:** this isn't an official WeChat feature. Reading local files and typing into
  the app are about as low-risk as unofficial tools get, but Tencent's terms don't
  allow automation. Use it for normal, human-paced messaging only.
* Tested with fake encrypted databases. The key finder is confirmed upstream for
  WeChat 4.0 to 4.1.15. Newer versions such as 4.2 need a real-machine check.

## Development

```bash
uv run --group dev pytest
```
