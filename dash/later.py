"""Messages to send later: at a chosen time, or once the usage limit has reset.

The queue is ~/.claude-dash/later.json. Nothing is sent unless this server is running."""
import json
import re
import secrets
import threading
import time
from pathlib import Path

from dash import relay

STORE = Path.home() / ".claude-dash/later.json"
POLL = 30
GRACE = 120        # seconds after a reset, so the new window is really open
SPACE = 90         # between two queued messages to one session
RETRY, TRIES = 300, 24  # about two hours of trying
MAX_WAITING = 20
AHEAD = 8 * 86400  # no further out than a weekly reset
_lock = threading.RLock()

MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
RESETS = re.compile(r"(?:([A-Za-z]{3})[a-z]* (\d{1,2})(?:, (\d{4}))?(?: at|,)? )?(\d{1,2})(?::(\d\d))?\s*([ap])m", re.I)


class LaterError(Exception):
    pass


def reset_at(text, now=None):
    """Epoch seconds for "2am" or "Jan 2, 2027 at 9:30pm" (this Mac's time). None if unreadable."""
    found = RESETS.fullmatch(str(text or "").strip())
    if not found:
        return None
    month, day, year, hour, minute, half = found.groups()
    now = now or time.time()
    today = time.localtime(now)
    hour = int(hour) % 12 + (12 if half.lower() == "p" else 0)
    if month and month.lower() not in MONTHS:
        return None

    def at(y, m, d):
        return time.mktime((y, m, d, hour, int(minute or 0), 0, 0, 0, -1))

    if not month:
        when = at(today.tm_year, today.tm_mon, today.tm_mday)
        return when + 86400 if when < now - 6 * 3600 else when
    m, d = MONTHS.index(month.lower()) + 1, int(day)
    when = at(int(year or today.tm_year), m, d)
    if not year and when < now - 180 * 86400:  # "Jan 2" said in December
        when = at(today.tm_year + 1, m, d)
    return when


def next_reset(windows, now=None):
    """(label, when) of the reset worth waiting for: a used-up weekly limit, else the 5-hour one."""
    now = now or time.time()
    full = [w for w in windows if (w.get("percent") or 0) >= 100]
    pick = sorted(full, key=lambda w: reset_at(w.get("resets"), now) or 0, reverse=True) or \
        [w for w in windows if w.get("label") == "5-hour limit"]
    for w in pick[:1]:
        when = reset_at(w.get("resets"), now)
        if when and when > now:
            return w["label"], when
    return None, None


def _load():
    try:
        return json.loads(STORE.read_text())
    except (OSError, ValueError):
        return []


def _store(items):
    STORE.parent.mkdir(mode=0o700, exist_ok=True)
    STORE.touch(mode=0o600)
    STORE.write_text(json.dumps(items))


def _change(item_id, **values):
    with _lock:
        items = _load()
        for item in items:
            if item["id"] == item_id:
                item.update(values)
        _store(items)


def add(session_id, title, text, at, reset=False):
    now = time.time()
    if not now - 60 <= at <= now + AHEAD:
        raise LaterError("Pick a time in the next 8 days.")
    with _lock:
        items = _load()
        if len(items) >= MAX_WAITING:
            raise LaterError("%d messages are already scheduled. Cancel one first." % MAX_WAITING)
        item = {"id": secrets.token_hex(6), "session": session_id, "title": title, "text": text,
                "at": at, "reset": reset, "state": "waiting", "tries": 0, "error": ""}
        _store(items + [item])
    return item


def cancel(item_id):
    with _lock:
        items = _load()
        if any(i["id"] == item_id and i["state"] == "sending" for i in items):
            raise LaterError("It is being sent right now.")
        _store([i for i in items if i["id"] != item_id])


def for_session(session_id):
    return [{"id": i["id"], "text": i["text"], "at": int(i["at"] * 1000), "reset": i["reset"],
             "state": i["state"], "error": i["error"]} for i in _load() if i["session"] == session_id]


def state(session_id):
    """Changes whenever for_session would, for the page's version check."""
    return ",".join("%s%s%d%s" % (i["id"], i["state"], i["at"], i["error"][:20]) for i in for_session(session_id))


def recover():
    """After a restart: a message caught mid-send may have arrived, so it is not sent again."""
    with _lock:
        for item in _load():
            if item["state"] == "sending":
                _change(item["id"], state="failed", error="The server stopped while sending. Check the chat.")


def run(rows, windows, deliver, tell, now=None):
    """Send what is due. One message per session, and only to a session that is idle."""
    now = now or time.time()
    status = {r["id"]: r["status"] for r in rows}
    handled = set()
    for item in sorted(_load(), key=lambda i: i["at"]):
        sid = item["session"]
        if item["state"] != "waiting" or sid in handled:
            continue
        handled.add(sid)  # keep their order: a later one never overtakes
        if item["at"] > now or status.get(sid) not in (None, "idle", "stopped"):
            continue
        if item["reset"]:
            used_up = [reset_at(w.get("resets"), now) for w in windows(sid) if (w.get("percent") or 0) >= 100]
            later = max([t for t in used_up if t and t > now], default=None)
            if later:
                _change(item["id"], at=later + GRACE)
                continue
        with _lock:
            if not any(i["id"] == item["id"] for i in _load()):
                continue  # cancelled meanwhile
            _change(item["id"], state="sending")
        try:
            deliver(item)
        except relay.RelayError as error:
            # after a time-out or an altered text it may have arrived: never send twice
            unsure = error.delivered or "Timed out" in str(error) or "changed the text" in str(error)
            tries = item["tries"] + 1
            if unsure or tries >= TRIES:
                _change(item["id"], state="failed", tries=tries, error=str(error)[:200])
                tell(item, False)
            else:
                _change(item["id"], state="waiting", tries=tries, at=now + RETRY, error=str(error)[:200])
            continue
        except Exception as error:  # unknown outcome, so do not repeat it
            _change(item["id"], state="failed", error="Could not send (%s). Check the chat." % type(error).__name__)
            tell(item, False)
            continue
        with _lock:
            left = [i for i in _load() if i["id"] != item["id"]]
            for other in left:
                if other["session"] == sid and other["state"] == "waiting":
                    other["at"] = max(other["at"], now + SPACE)
            _store(left)
        tell(item, True)


def watch(list_rows, windows, deliver, tell):
    recover()
    while True:
        try:
            if _load():
                run(list_rows(), windows, deliver, tell)
        except Exception as error:  # a bad pass must not stop the queue
            print("Scheduled send check failed:", type(error).__name__, flush=True)
        time.sleep(POLL)
