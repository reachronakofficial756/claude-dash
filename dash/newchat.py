"""Open a new chat in this Mac's Claude app, from the phone.

Uses the app's own link (claude://code/new), which picks the folder and fills in the message.
It does not send it: that is done at the Mac, where the app may also ask to trust the folder."""
import os
import subprocess
import urllib.parse
from pathlib import Path

from dash import antigravity, codex, sessions, system

MAX_TEXT = 4000


class NewChatError(Exception):
    pass


def _projects(home):
    """Folders that already have chats, newest first."""
    seen = {}
    for data in sorted(sessions._records(home), key=lambda d: d.get("lastActivityAt") or 0, reverse=True):
        path = data.get("cwd")
        if path and os.path.isdir(path):
            seen.setdefault(path, True)
    return list(seen)


def _inside(home, folder):
    """The real path of a folder that may be browsed: in the home folder, not hidden, not app data."""
    root = home.resolve()
    real = Path(folder).resolve()
    if real != root and root not in real.parents:
        raise NewChatError("Only folders inside your home folder can be opened.")
    parts = real.relative_to(root).parts
    if any(p.startswith(".") for p in parts) or (parts and parts[0] in ("Library", "AppData")):
        raise NewChatError("That folder is private.")
    if not real.is_dir():
        raise NewChatError("That folder is not there any more.")
    return real


def folders(path="", home=Path.home(), app="claude"):
    """One level of the home folder, plus the projects that already have chats."""
    real, root = _inside(home, path or home), home.resolve()
    names, error = [], ""
    try:
        for child in real.iterdir():
            try:
                _inside(home, child)
            except (NewChatError, OSError):
                continue
            if not child.name.startswith("."):
                names.append(child.name)
    except OSError:  # macOS can refuse to list Desktop, Documents or Downloads
        error = "This computer did not allow that folder to be listed."
    return {"path": str(real), "parent": "" if real == root else str(real.parent), "home": str(root),
            "folders": sorted(names, key=str.lower), "projects": {"antigravity": antigravity, "codex": codex}[app].projects(home)
            if app in ("antigravity", "codex") else _projects(home), "error": error}


def make_folder(parent, name, home=Path.home(), app="claude"):
    name = name.strip()
    if not name or len(name) > 80 or name.startswith(".") or "/" in name or "\0" in name:
        raise NewChatError("Give the folder a plain name, without slashes.")
    path = _inside(home, parent or home) / name
    if path.exists():
        raise NewChatError("There is already something called %s here." % name)
    try:
        _inside(home, path.parent)
        path.mkdir()
    except OSError:
        raise NewChatError("This computer did not allow a folder to be made there.")
    return folders(str(path), home, app)


def _allowed(folder, known, home):
    if folder not in known:  # a project may live outside the home folder
        if not folder or _inside(home, folder) == home.resolve():
            raise NewChatError("Pick a project folder, not the whole home folder.")


def start_antigravity(text, folder, home=Path.home()):
    """Unlike Claude's app, agy starts the chat at once: (session id, folder)."""
    text = text.strip()
    if not text or len(text) > MAX_TEXT:
        raise NewChatError("Write a first message of up to %d characters." % MAX_TEXT)
    _allowed(folder, antigravity.projects(home), home)
    return antigravity.start(text, folder, home), folder


def start_codex(text, folder, home=Path.home()):
    """Codex can start the chat at once too: (session id, folder)."""
    text = text.strip()
    if not text or len(text) > MAX_TEXT:
        raise NewChatError("Write a first message of up to %d characters." % MAX_TEXT)
    _allowed(folder, codex.projects(home), home)
    return codex.start(text, folder, home), folder


def open_chat(text, folder, home=Path.home()):
    text = text.strip()
    if len(text) > MAX_TEXT:
        raise NewChatError("Keep the first message under %d characters." % MAX_TEXT)
    if not (system.MAC or system.WINDOWS):
        raise NewChatError("New chats need the Claude app on macOS or Windows.")
    _allowed(folder, _projects(home), home)
    query = {"folder": folder}
    if text:
        query["q"] = text
    url = "claude://code/new?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
    try:
        system.open_url(url)
    except (OSError, subprocess.SubprocessError):
        raise NewChatError("Could not open the Claude app on that computer.")
    return folder
