# Contributing

Thanks for helping. Windows testing is the most useful thing right now.

- Run `python3 -m unittest tests.test_dash` before opening a pull request. Add a test for a fix.
- Keep the server on the standard library. `dash/system.py` is the place for anything that differs
  between operating systems.
- Test with a fake home folder or your own throwaway session. Never send test messages into real work.
- Do not include tokens, transcripts or screenshots of real sessions in issues or commits.
  `claude-dash doctor` output is a good start for a bug report; remove your email address first.

## Layout

| File | Part |
|---|---|
| `dash/server.py` | The page and JSON API |
| `dash/cli.py`, `dash/service.py` | The `claude-dash` command and running in the background |
| `dash/sessions.py` | Reads the desktop app's sessions. Never writes |
| `dash/antigravity.py` | Reads Antigravity chats and continues them with `agy` |
| `dash/codex.py` | Reads Codex chats and continues them with `codex` |
| `dash/relay.py` | Sends a message through a headless `claude` call |
| `dash/static/index.html` | The phone page |
