"""Phone notifications (Web Push) when a session replies or asks something.

Needs `pywebpush` (installed in ~/.claude-dash/venv) and the page opened over https."""
import base64
import json
import os
import re
import threading
import time
from pathlib import Path

try:
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush
except ImportError:  # the dashboard still works, only without notifications
    webpush = None

FOLDER = Path.home() / ".claude-dash"
POLL = 5
SETTLE = 2  # polls a session must stay idle, so a short pause is not "finished"
BODY = 90
GAP = 120  # seconds between two "replied" notes for one session
MAX_SUBSCRIPTIONS = 10
_lock = threading.Lock()


def public_key():
    """The server's push key, made on first use. None when push is not installed."""
    if webpush is None:
        return None
    from cryptography.hazmat.primitives import serialization
    path = FOLDER / "vapid.pem"
    with _lock:
        if not path.exists():
            FOLDER.mkdir(mode=0o700, exist_ok=True)
            key = Vapid()
            key.generate_keys()
            path.touch(mode=0o600)
            key.save_key(str(path))
    raw = Vapid.from_file(str(path)).public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def load():
    try:
        return json.loads((FOLDER / "push.json").read_text())
    except (OSError, ValueError):
        return []


def _store(items):
    path = FOLDER / "push.json"
    FOLDER.mkdir(mode=0o700, exist_ok=True)
    path.touch(mode=0o600)
    path.write_text(json.dumps(items))


def subscribe(subscription):
    """Remember one phone. Raises ValueError for anything that is not a push subscription."""
    try:
        clean = {"endpoint": str(subscription["endpoint"]),
                 "keys": {k: str(subscription["keys"][k]) for k in ("p256dh", "auth")}}
    except (KeyError, TypeError):
        raise ValueError("not a subscription")
    if not clean["endpoint"].startswith("https://"):
        raise ValueError("not a subscription")
    with _lock:
        others = [s for s in load() if s["endpoint"] != clean["endpoint"]]
        _store((others + [clean])[-MAX_SUBSCRIPTIONS:])
    return clean


def send(note, only=None):
    """Deliver to every phone, forgetting the ones the push service says are gone."""
    gone = []
    for subscription in [only] if only else load():
        try:
            webpush(subscription, json.dumps(note), vapid_private_key=str(FOLDER / "vapid.pem"),
                    vapid_claims={"sub": "mailto:dashboard@example.com"}, ttl=3600, timeout=10)
        except WebPushException as error:
            if getattr(error.response, "status_code", None) in (404, 410):
                gone.append(subscription["endpoint"])
            else:
                print("Notification failed:", getattr(error.response, "status_code", "no reply"), flush=True)
        except OSError:
            print("Notification failed: push service not reachable", flush=True)
    if gone:
        with _lock:
            _store([s for s in load() if s["endpoint"] not in gone])


def _short(text):
    # Chrome on Android hides notifications it takes for spam, so keep them short and
    # plain: no links, file paths or markdown.
    plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", str(text or ""))
    plain = re.sub(r"https?://\S+|(?<!\S)~?/\S+/\S*|[*`#|>]", "", plain)
    line = " ".join(plain.split())
    return line if len(line) <= BODY else line[:BODY - 1] + "…"


def events(state, rows, look):
    """Compare sessions with the last poll and return what is worth a notification.

    `look(row)` returns (waiting box or None, last reply text). `state` is updated in place."""
    notes = []
    for row in rows:
        key = (row["machine"], row["id"])
        old = state.get(key)
        now = state.setdefault(key, {"working": False, "quiet": 0, "asked": None, "before": row.get("summary")})
        status = row["status"]
        kind = body = None
        if status == "busy":
            if not now["working"]:
                now.update(working=True, before=row.get("summary"))
            now["quiet"] = 0
            box = look(row)[0]
            if box and box["dialog"] and box["key"] != now["asked"]:
                now["asked"], kind, body = box["key"], "is asking", box["ask"]
        elif status != "stopped" and now["working"]:
            now["quiet"] += 1
            # any state other than idle means it is waiting on something, so say so at once
            if status != "idle" or now["quiet"] >= SETTLE:
                now["working"] = False
                box, reply = look(row)
                fresh = row.get("summary") if row.get("summary") != now["before"] else None
                if box and box["key"] != now["asked"]:
                    now["asked"], kind, body = box["key"], "needs your choice", box["ask"]
                elif status != "idle":
                    kind, body = "is waiting for you", row.get("needsAction") or reply
                else:
                    kind, body = "replied", fresh or reply or row.get("summary")
        elif status == "stopped":
            now["working"] = False
        if kind == "replied":
            if time.monotonic() - now.get("replied", -GAP) < GAP:
                kind = None
            else:
                now["replied"] = time.monotonic()
        if kind and old is not None:
            notes.append({"title": "%s %s" % (_short(row["title"])[:60], kind), "body": _short(body),
                          "machine": row["machine"], "id": row["id"]})
    return notes


MORNING = 9  # hour of the day for the loose ends reminder


def morning(count, now=None):
    """Once a day, from MORNING on, say how many loose ends are waiting."""
    now = now or time.localtime()
    mark, today = FOLDER / "morning.txt", time.strftime("%Y-%m-%d", now)
    if now.tm_hour < MORNING or (mark.exists() and mark.read_text() == today):
        return
    waiting = count()
    mark.write_text(today)
    if waiting:
        send({"title": "Loose ends", "body": "%d thing%s your sessions left unfinished."
              % (waiting, "" if waiting == 1 else "s"), "id": "", "machine": ""})


def watch(list_rows, look, count_loose):
    state = {}
    while True:
        time.sleep(POLL)
        try:
            if not load():
                state.clear()
                continue
            for note in events(state, list_rows(), look):
                send(note)
            morning(count_loose)
        except Exception as error:  # a bad poll must not end notifications for good
            print("Notification check failed:", type(error).__name__, flush=True)
