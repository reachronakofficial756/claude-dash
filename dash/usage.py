"""Plan usage limits for the account a session belongs to. Never reads credentials.

Two sources: `claude -p /usage` (live, uses no tokens) and the history file the desktop app
keeps (older, but one per profile). Live figures cover the command-line login, plus any extra
login made with CLAUDE_CONFIG_DIR=~/.claude-dash/logins/<name>."""
import glob
import json
import re
import threading
import time
from pathlib import Path

from dash import antigravity, codex, relay, sessions

REFRESH, RETRY = 300, 900  # seconds; the usage service rate-limits frequent asking
FIVE_HOURS, WEEK = 5 * 3600, 7 * 86400
LINE = re.compile(r"^\s*Current (session|week \(([^)]+)\)): (\d+)(?:\.\d+)?% used(?:.*?resets ([^(\n]+))?", re.M)

_lock = threading.Lock()
_live = {}  # config dir -> {"next": when to ask again, "reading": last good one}


def parse(text):
    windows = []
    for kind, scope, percent, resets in LINE.findall(text):
        label = "5-hour limit" if kind == "session" else "Weekly · " + scope
        windows.append({"label": label, "percent": int(percent), "resets": resets.strip(),
                        "lasts": FIVE_HOURS if kind == "session" else WEEK})
    return windows


def _ask(config_dir):
    """One login's limits, asked for at most every REFRESH seconds."""
    cached = _live.setdefault(config_dir, {"next": 0, "reading": None})
    if time.time() < cached["next"]:
        return cached["reading"]
    cached["next"] = time.time() + RETRY
    try:
        windows = parse(relay.run_claude(
            ["-p", "--no-session-persistence", "--strict-mcp-config", "--setting-sources", ""],
            "/usage", 60, config_dir).stdout)
        login = json.loads(relay.run_claude(["auth", "status"], "", 30, config_dir).stdout)
        if login.get("loggedIn"):
            # keep the account even when the figures could not be read
            old = cached["reading"] or {"at": 0, "windows": []}
            cached["reading"] = {"org": login["orgId"], "account": login.get("email") or "",
                                 "at": time.time() if windows else old["at"],
                                 "windows": windows or old["windows"]}
        if windows:
            cached["next"] = time.time() + REFRESH
    except (relay.RelayError, OSError, ValueError, KeyError):
        pass  # keep the last good reading
    return cached["reading"]


def live(home, org):
    """The reading of whichever command-line login belongs to this organisation."""
    extra = sorted(glob.glob(str(home / ".claude-dash/logins/*")))
    with _lock:
        for config_dir in [None] + extra:
            reading = _ask(config_dir)
            if reading and reading["org"] == org:
                return reading
    return None


def history(home, org):
    """The newest sample the desktop app saved for this account, and the account's email."""
    best, email = None, ""
    for folder, _, label in sessions.profiles(home):
        try:
            for sample in json.loads((folder / "plan-usage-history.json").read_text())["samples"]:
                if sample["org"] != org:
                    continue
                email = email or label
                if best and sample["t"] / 1000 <= best["at"]:
                    continue
                windows = [{"label": name, "percent": int(sample["u"][key]), "resets": "", "lasts": lasts}
                           for key, name, lasts in (("fh", "5-hour limit", FIVE_HOURS),
                                                    ("sd", "Weekly · all models", WEEK))
                           if key in sample["u"]]
                best = {"org": org, "at": sample["t"] / 1000, "windows": windows}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return best, email


def report(home, session_id):
    """The session's account and both limits. A figure that is not known is None, never guessed."""
    if antigravity.owns(session_id):
        return antigravity.usage(home, session_id)
    if codex.owns(session_id):
        return codex.usage(home, session_id)
    org, profile = sessions.account_of(home, session_id)
    mine = live(home, org)
    saved, email = history(home, org)
    readings = sorted((r for r in (mine, saved) if r), key=lambda r: r["at"])
    found = {label: {"label": label, "percent": None, "resets": "", "at": None}
             for label in ("5-hour limit", "Weekly · all models")}
    for reading in readings:  # oldest first, so the newest wins
        for w in reading["windows"]:
            # a figure older than its own window says nothing about now
            if time.time() - reading["at"] < w["lasts"]:
                found[w["label"]] = {"label": w["label"], "percent": w["percent"],
                                     "resets": w["resets"], "at": int(reading["at"] * 1000)}
    return {"account": mine["account"] if mine else email, "profile": profile,
            "windows": list(found.values())}
