# Claude Dash

**Your Claude Code, OpenAI Codex and Google Antigravity sessions, on your phone.** See what every session is
doing, read the chat, and send it the next instruction. It runs on your own computer and is reached only over your
own [Tailscale](https://tailscale.com) network. No cloud service, no account with us, no tracking.

> Unofficial. Not affiliated with or endorsed by Anthropic, OpenAI or Google. "Claude" is Anthropic's
> trademark, "Codex" is OpenAI's and "Antigravity" is Google's.

## Install

**macOS**, in Terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/saiyam0211/claude-dash/main/install.sh | sh
```

**Windows**, in PowerShell:

```powershell
irm https://raw.githubusercontent.com/saiyam0211/claude-dash/main/install.ps1 | iex
```

That one command installs Claude Dash, checks your setup, starts it in the background (and at every
login), and prints a QR code. Scan it with your phone and you are in. Then use your browser's
**Add to Home Screen** to make it feel like an app.

The link works **from anywhere** (mobile data, another Wi-Fi), as long as Tailscale is on for both the
computer and the phone, and the computer is awake.

### Or let your coding agent do it

Paste this into Claude Code or Codex **on the computer** you want to reach:

```text
Install and set up Claude Dash (https://github.com/saiyam0211/claude-dash) on this computer.

1. Read the repository's README and its installer for this system (install.sh, or install.ps1
   on Windows) before running anything.
2. Check what is needed: Python 3.9 or newer, Tailscale installed and connected, and the Claude
   desktop app, Codex and/or Google Antigravity. Tell me what is missing and how to get it.
3. Run the installer from the README's Install section.
4. Run `claude-dash doctor` (it may be at ~/.local/bin/claude-dash) and fix what you can.
5. Leave these to me and give me the exact command for each: logging in (claude, codex, agy,
   Tailscale) and `claude-dash phone`, which shows the QR code for my phone.
6. Finish with `claude-dash status` and tell me what works and what is still waiting on me.

Never print, read or repeat the access token, the phone link or any login file. Do not expose the
port to the internet, forward it, or turn on Tailscale Funnel.
```

### Before you start

| You need | Why |
|---|---|
| At least one of: the [Claude desktop app](https://claude.ai/download) with a Code session, [Codex](https://openai.com/codex) (app or CLI), or [Google Antigravity](https://antigravity.google) | The sessions you will see |
| [Tailscale](https://tailscale.com/download) on the computer **and** the phone, same account | How the phone reaches the computer |
| Python 3.9 or newer | The installer tells you how to get it if it is missing |
| [GitHub CLI](https://cli.github.com), optional | Only for the pull request view |

Setup also asks you to log in once to the command line of each app you have (`claude`, `codex`, and
Antigravity's `agy`). That login is what sends your messages.

With more than one app, the page has a **Claude / Codex / Antigravity** switcher. Tap a name or swipe the
list sideways. Each app has its own colour, and a badge shows how many of its sessions are working.

**Platform status:** built and used on macOS. **Windows support is new and has not yet been tried on
a real machine**; reports and fixes are very welcome. Sending messages on Windows needs a recent
Claude Code (2.1.234 or newer).

## Page not opening on your phone?

Run `claude-dash doctor` on the computer. It checks each of these and tells you what to fix.

| What you see | Usual cause |
|---|---|
| The page never loads | Tailscale is switched off on the phone, or the phone uses another account |
| The page never loads, Tailscale is on | Another VPN on the phone (only one can be on), the computer is asleep, or its firewall blocks Python |
| "Wrong token" | An old link. Run `claude-dash phone` and scan again |
| "Cannot reach your computer" | It went to sleep, Tailscale disconnected, or Claude Dash was stopped |

Setup waits for your phone to connect and says what to check if it does not.

## Commands

| Command | What it does |
|---|---|
| `claude-dash setup` | Check everything, start, and connect your phone |
| `claude-dash phone` | Show the QR code and link again |
| `claude-dash status` | Is it running, and where |
| `claude-dash doctor` | Find out why something is not working |
| `claude-dash start` / `stop` | Run in the background (and at login), or stop |
| `claude-dash logs` | Show the server log |
| `claude-dash notifications on` | Phone notifications when a session replies or asks something |
| `claude-dash peer add` | Show a second computer on the same page |
| `claude-dash update` / `uninstall` | Get the latest version, or remove it |

## Codex

Same install, same page. Claude Dash reads the chats Codex keeps in `~/.codex` (app, CLI and IDE
extension) and continues them with the `codex` command, preferring the one inside the Codex app. It never
opens a token or login file.

| Feature | In Codex |
|---|---|
| Chat, tool calls, screenshots, subagents, pull request checks | Yes |
| Send, attachments, send later, loops, undo, suggestions, notifications | Yes |
| Usage (**i** button) and send when the limit resets | Yes, from the limits Codex recorded after its last turn |
| Loose ends | From each chat's last reply |
| New chat | Starts at once on the computer, not just filled in |
| Task-list checklists | No |

Good to know:

- A chat **open in the Codex app** takes your message into its queue, so it runs with that app's own
  permission settings, even while it is busy.
- Otherwise the turn runs in the background with the `workspace-write` sandbox: it can edit files in the
  project, has no network by default, and nothing that needs approval is approved. Set
  `"codex_sandbox": "read-only"` in the config to forbid edits. Full access is never used.
- Messages use the chat's own model (`"codex_model"` overrides it). Suggestions and loop checks use
  `"codex_small_model"` (default `gpt-6-luna`), in a throwaway session that is not saved.
- Tried on macOS only. Codex's database layout is undocumented, so an update can break this.

## Antigravity

Same install, same page. Claude Dash reads the chats Antigravity keeps in `~/.gemini/antigravity`
and continues them with Antigravity's own `agy` command. It never opens a token or login file.

| Feature | In Antigravity |
|---|---|
| Chat, plans, tool calls, subagents, pull request checks | Yes |
| Send, attachments, send later at a time, loops, undo, suggestions, notifications | Yes |
| Loose ends | From each chat's last reply (Antigravity writes no closing summary) |
| Usage (**i** button) | The chat's model and whatever `agy usage` reports |
| Send when the limit resets | No, the reset time is not available. Pick a time |
| New chat | Starts at once on the computer, not just filled in |

Good to know:

- A phone cannot approve permission prompts, so a step that needs your OK is refused or waits. To let
  file edits through, set `"antigravity_flags": ["--mode", "accept-edits"]` in the config. To let
  specific CLI tools run (such as `gh` or `az`), add `"antigravity_allow_commands": ["gh", "az"]` —
  passed per session via `agy --settings`, never saved into `~/.gemini`. On Windows, Antigravity
  disables prefix matching for PowerShell commands, so plain names expand to a full-string regex that
  excludes shell chaining, redirects and subexpressions (`; & | \` $ < > ( )`); explicit `command(...)` entries pass through
  as-is. Run `claude-dash start` after changing the config.
- If a chat is **open on the computer** (IDE or desktop app), there is no supported way for `agy` to
  push a message into that open window so it refreshes live. Your message is saved to it and answered,
  but the open IDE chat does not refresh by itself. To see it, open the command palette in the IDE and
  run **Developer: Reload Window** (or reopen the chat). Do this when nothing is running there, and
  avoid typing in both at once. (On Windows, Claude Dash cannot detect which Antigravity chats are open.)
- Current chats live in `~/.gemini/antigravity` (indexed by `conversation_summaries.db`). Older
  pre-migration IDE files in `~/.gemini/antigravity-ide` have no `conversation_summaries.db` and are
  not read.
- If a message arrives in the chat but fails with a permission error (such as
  `Permission 'aiplatform.endpoints.predict' denied`), that Google account or project has no model
  access. Run `agy logout`, then `agy login` to sign in again, or ask your project admin for the
  Vertex AI User role (`roles/aiplatform.user`). `claude-dash doctor` checks model access with one
  small probe prompt and removes that test chat using `agy conversations clean`.
- Messages use the chat's last model. `"antigravity_model"` in the config overrides it (`agy models`
  lists the names).
- Older chats that Antigravity keeps without a readable transcript are not listed.
- New and tried on macOS (and checked against `agy 1.6.7` on Windows). Antigravity's files are undocumented, so an update can break this.

## What you can do from the phone

- **Read every session**: chat, plans, tool calls, screenshots, agents, and pull request checks.
- **Send messages** and attach up to 5 files (10 MB).
- **Send later**: at a time you pick, or when your usage limit resets.
- **Loops**: give a goal, and the session keeps working until a separate small model confirms it is met.
- **Undo**: put the project files back to how they were before a message from your phone.
- **Loose ends**: what each session said it had not finished.
- **Usage limits** of the account each session belongs to (the **i** button).
- **New chat**: open one in the Claude app with the folder and first message filled in.

## Security

Anyone with your link or token can instruct your coding sessions, so treat it like a password.

- The server listens only on `127.0.0.1` and your Tailscale address, never on your Wi-Fi or the internet.
- Every API request needs the token in `~/.claude-dash/config.json`.
- The page is plain HTTP; Tailscale encrypts the traffic. Do not expose the port any other way
  (no port forwarding, no Tailscale Funnel).
- To change the token, edit that file and run `claude-dash start`.

## Good to know

- A message from your phone arrives in the session as coming **from another Claude session**, not
  from you. It cannot approve permission prompts, and Claude may wait for your OK at the computer.
- Only running sessions can be messaged, and the computer must be awake with the Claude app open.
  Claude Dash prevents idle sleep while it runs; a closed laptop lid still sleeps.
  Set `"keep_awake": false` in the config to turn that off.
- Sending a message, asking for a suggestion and checking a loop use a little of your Claude usage.
- Undo restores files only. Nothing already sent, deployed or written to a database is reversed.
  Secrets, `.git`, dependency folders and files over 5 MB are never saved or touched.
- On macOS you may be asked to let Python access folders such as Documents. Undo and New chat need that.
- Features above that mention Claude work for Codex and Antigravity too, with the differences listed in their sections.
- It reads files the desktop apps write for themselves. They are undocumented, so an app update can
  break it. If it does, please open an issue.

## More

<details>
<summary>Two computers on one page</summary>

Install on both. On the computer you want to open from your phone:

```bash
claude-dash peer add laptop http://100.x.y.z:8787
```

It asks for the other computer's token (shown by `claude-dash phone` there).
</details>

<details>
<summary>Several Claude accounts</summary>

Extra desktop profiles, including ones made with `claude-desktop-twins`, are listed automatically.
For live usage limits of another account, log it in once, using the full path to your `claude` program:

```bash
CLAUDE_CONFIG_DIR=~/.claude-dash/logins/work claude auth login
```
</details>

<details>
<summary>Settings</summary>

`~/.claude-dash/config.json` holds `name` (the label on each session), `token`, `peers`, `port`
(default 8787), `keep_awake`, `codex_model`, `codex_small_model`,
`codex_sandbox`, `antigravity_model`, `antigravity_flags` and `antigravity_allow_commands`. Run `claude-dash start` after changing it.
</details>

## Develop

No build step. The server uses only the Python standard library; the page is one HTML file.

```bash
git clone https://github.com/saiyam0211/claude-dash
cd claude-dash
python3 -m dash run
python3 -m unittest tests.test_dash
```

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the [MIT License](LICENSE).
