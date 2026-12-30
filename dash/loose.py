"""Loose ends: what each session's latest closing recap says is not done. No model calls."""
import hashlib
import json
import re
import threading
import time
from pathlib import Path

from dash import antigravity, codex, sessions

DAYS = 7
STORE = Path.home() / ".claude-dash/dropped.json"
OPEN = re.compile(
    r"\b(not|untested|unverified|unchecked|still|yet|pending|waiting|remains?|needs?(?! you\b)|hasn't|haven't|isn't|aren't|"
    r"couldn't|didn't|wasn't|left to)\b", re.I)
_cache = {}  # session id -> (transcript version, (recap, at))
_lock = threading.Lock()


def pick(recap):
    """The sentences of a recap that admit something is unfinished."""
    found = []
    for sentence in re.split(r"(?<=[.!?])\s+", recap.strip()):
        for part in sentence.split("; "):
            part = part.strip().rstrip(".")
            if OPEN.search(part) and not part.lower().startswith("nothing"):
                found.append(part[0].upper() + part[1:] + ".")
    return found


def _latest(home, session_id):
    """The last closing recap, unless the chat has moved on to a newer report without one."""
    version = sessions.version(home, session_id)
    cached = _cache.get(session_id)
    if cached and cached[0] == version:
        return cached[1]
    found = ("", None)
    for item in reversed(sessions.messages(home, session_id)):
        if antigravity.owns(session_id) or codex.owns(session_id):  # no closing recap there, so the last reply
            if item["role"] == "assistant":
                found = (item["text"][-700:], item["at"])
                break
            continue
        if item["role"] == "tool" and item["name"] == "mcp__ccd_turn__wrap_up":
            found = (item["input"].get("recap", ""), item["at"])
            break
    _cache[session_id] = (version, found)
    return found


def key(session_id, text):
    return hashlib.sha256(("%s\n%s" % (session_id, text)).encode()).hexdigest()[:16]


def collect(home=Path.home()):
    rows = []
    since = (time.time() - DAYS * 86400) * 1000
    for row in sessions.list_sessions(home):
        if row["lastActivityAt"] < since:
            continue
        recap, at = _latest(home, row["id"])
        rows += [{"key": key(row["id"], text), "id": row["id"], "title": row["title"], "folder": row["folder"],
                  "status": row["status"], "text": text, "at": at or ""} for text in pick(recap)]
    return sorted(rows, key=lambda r: r["at"])  # oldest first


def dropped():
    try:
        return json.loads(STORE.read_text())
    except (OSError, ValueError):
        return []


def drop(item_key):
    with _lock:
        STORE.parent.mkdir(mode=0o700, exist_ok=True)
        keys = [k for k in dropped() if k != item_key] + [str(item_key)[:32]]
        STORE.write_text(json.dumps(keys[-1000:]))
