"""Undo for changes asked for from the phone.

Before a dashboard message is delivered, the session's project folder is saved. Undo puts
the files back to that point; redo puts back what undo replaced. Only files are restored:
nothing already sent, deployed or written to a database is reversed.

Secrets, dependency and build folders, symlinks and very large files are never saved, and
so never overwritten or deleted either."""
import datetime
import fnmatch
import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path

STORE = Path.home() / ".claude-dash/rewind"
MAX_FILES = 4000
MAX_FILE = 5 * 1024 * 1024
MAX_TOTAL = 100 * 1024 * 1024
KEEP = 20  # undo points per folder
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target",
             ".next", ".nuxt", ".cache", ".gradle", "Pods", "DerivedData", ".dart_tool"}
SECRETS = (".env", ".env.*", "*.pem", "*.key", "*.p8", "*.p12", "*.pfx", "*.jks", "*.keystore",
           "id_rsa*", "id_ed25519*", "credentials*", "secrets*", "serviceaccount*.json",
           ".netrc", ".npmrc", ".ds_store")
_lock = threading.RLock()


class RewindError(Exception):
    pass


def _private(name):
    return any(fnmatch.fnmatch(name.lower(), pattern) for pattern in SECRETS)


def _safe_folder(folder):
    """A project folder, not the home folder or one of the big ones around it."""
    if not folder or not os.path.isdir(folder):
        raise RewindError("This session has no project folder.")
    real, home = Path(folder).resolve(), Path.home().resolve()
    wide = [home / n for n in ("Desktop", "Documents", "Downloads", "Library", "AppData")]
    if real == home or real in home.parents or real in wide:
        raise RewindError("Undo is off for %s: it is not a single project." % real.name)
    return real


def _keep(data, store):
    digest = hashlib.sha256(data).hexdigest()
    blob = STORE / "blobs" / digest
    if store and not blob.exists():
        blob.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        part = blob.with_suffix(".part")
        part.touch(mode=0o600)
        part.write_bytes(data)
        os.replace(part, blob)
    return digest


def scan(folder, store=True):
    """Save every file (with store=False only fingerprint it) and return {files: {path: [digest, mode]}, skipped: [path]}."""
    files, skipped, total = {}, [], 0
    for base, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(base, d))]
        for name in names:
            path = os.path.join(base, name)
            if _private(name) or os.path.islink(path) or not os.path.isfile(path):
                continue
            relative = os.path.relpath(path, folder).replace(os.sep, "/")
            try:
                info = os.stat(path)
                if info.st_size > MAX_FILE:
                    skipped.append(relative)
                    continue
                total += info.st_size
                if total > MAX_TOTAL or len(files) >= MAX_FILES:
                    raise RewindError("This project is too large for undo.")
                with open(path, "rb") as f:
                    files[relative] = [_keep(f.read(), store), info.st_mode & 0o777]
            except OSError:
                skipped.append(relative)
    return {"files": files, "skipped": skipped}


def _point_path(point_id):
    if not point_id or not str(point_id).isalnum():
        raise RewindError("Unknown undo point.")
    return STORE / "points" / (str(point_id) + ".json")


def _read(point_id):
    try:
        return json.loads(_point_path(point_id).read_text())
    except (OSError, ValueError):
        raise RewindError("That undo point is no longer kept.")


def _write(point):
    path = _point_path(point["id"])
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.touch(mode=0o600)
    path.write_text(json.dumps(point))


def _points():
    out = []
    for path in (STORE / "points").glob("*.json"):
        try:
            out.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda p: p["created"])


def _prune():
    """Drop old points, then any saved file no point still needs."""
    by_folder = {}
    for point in _points():
        by_folder.setdefault(point["folder"], []).append(point)
    used, dropped = set(), False
    for group in by_folder.values():
        for point in group[:-KEEP]:
            _point_path(point["id"]).unlink(missing_ok=True)
            dropped = True
        for point in group[-KEEP:]:
            for state in (point["before"], point.get("after"), point.get("safety")):
                used.update(digest for digest, _ in (state or {}).get("files", {}).values())
    if dropped:
        for blob in (STORE / "blobs").iterdir():
            if blob.name not in used:
                blob.unlink(missing_ok=True)


def save(session_id, folder, text, busy=False):
    """Make an undo point before a message is delivered. Returns its id."""
    with _lock:
        real = _safe_folder(folder)
        STORE.mkdir(mode=0o700, parents=True, exist_ok=True)
        point = {"id": secrets.token_hex(8), "session": session_id, "folder": str(real),
                 "created": time.time(), "text": text, "undone": False, "busy": busy, "before": scan(real)}
        _write(point)
        _prune()
        return point["id"]


def discard(point_id):
    """The message was not delivered, so there is nothing to undo."""
    with _lock:
        _point_path(point_id).unlink(missing_ok=True)


def _when(item):
    try:
        return datetime.datetime.fromisoformat(item["at"].replace("Z", "+00:00")).timestamp()
    except (AttributeError, KeyError, TypeError, ValueError):
        return 0


def hide(session_id, items):
    """Leave out each undone message and what followed it, up to the moment it was undone.

    Only the dashboard's view changes: the session's own history is never edited."""
    for point in _points():
        if point["session"] != session_id or not point["undone"]:
            continue
        sent = point["text"].strip()
        start = next((i for i, item in enumerate(items) if item["role"] == "relayed"
                      and _when(item) >= point["created"] - 5 and sent in item["text"]), None)
        if start is None:
            continue
        end = start
        while end < len(items) and _when(items[end]) <= point["undone_at"]:
            end += 1
        items = items[:start] + items[end:]
    return items


def state(session_id):
    """Changes whenever an undo or redo does, so phones know to fetch the chat again."""
    return ",".join("%s@%d" % (p["id"], p["undone_at"]) for p in _points()
                    if p["session"] == session_id and p["undone"])


def for_session(session_id):
    """The session's undo points, with how many files an undo would change now."""
    found, scans = [], {}
    for point in (p for p in _points() if p["session"] == session_id):
        folder, files = point["folder"], None
        try:
            if folder not in scans:
                scans[folder] = scan(_safe_folder(folder), store=False)
            files = sum(map(len, _changes(scans[folder], point["before"])))
        except (RewindError, OSError):
            pass
        found.append({"id": point["id"], "text": point["text"], "undone": point["undone"],
                      "undoneAt": point.get("undone_at"),
                      "at": point["created"], "files": files, "busy": point.get("busy", False)})
    return found


def _changes(now, target):
    """(paths to write, paths to delete) to turn the folder from `now` into `target`."""
    unknown = set(now["skipped"]) | set(target["skipped"])
    write = [p for p, v in target["files"].items() if now["files"].get(p) != v and p not in unknown]
    delete = [p for p in now["files"] if p not in target["files"] and p not in unknown]
    return sorted(write), sorted(delete)


def _linked(root, relative):
    """True when the path goes through a symlink, which must not be written through."""
    path = root
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink():
            return True
    return False


def apply(session_id, point_id, redo=False, dry=False):
    """Undo (or redo) one point. With dry=True only say what would change."""
    with _lock:
        point = _read(point_id)
        if point["session"] != session_id:
            raise RewindError("That undo point belongs to another session.")
        if point["undone"] != redo:
            raise RewindError("Already redone." if redo else "Already undone.")
        root = _safe_folder(point["folder"])
        now = scan(root)
        target = point["after"] if redo else point["before"]
        write, delete = _changes(now, target)
        edited = bool(redo and any(_changes(now, point["before"])))
        result = {"write": write, "delete": delete, "editedSince": edited}
        if dry:
            return result
        # keep what is about to be replaced, whatever happens next
        point["safety"] = now
        if not redo:
            point["after"] = now
        _write(point)
        for relative in delete:
            if _linked(root, relative):
                continue
            path = root / relative
            path.unlink(missing_ok=True)
            for parent in path.parents:
                if parent == root or any(parent.iterdir()):
                    break
                parent.rmdir()
        for relative in write:
            if _linked(root, relative) or (root / relative).is_dir():
                continue
            digest, mode = target["files"][relative]
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.parent / (".rewind-" + secrets.token_hex(4))
            part.write_bytes((STORE / "blobs" / digest).read_bytes())
            os.chmod(part, mode)
            os.replace(part, path)
        point["undone"] = not redo
        point["undone_at"] = None if redo else time.time()
        _write(point)
        return result
