"""OpenAI Codex sessions (the Codex app, CLI and IDE extension): read from the databases Codex
keeps, prompted with its own `codex` command.

Ids carry a "codex:" prefix so they can never be taken for a Claude session. Nothing under
~/.codex is ever written by this file, and no token or login file is read."""
import base64
import datetime
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from dash import relay, system

PREFIX = "codex:"
STORE = Path.home() / ".claude-dash/codex.json"
TEXT_LIMIT = 20_000
TOOL_LIMIT = 4_000
ITEM_LIMIT = 800       # newest history items read for one chat
TAIL_BYTES = 1_000_000
CONFIRM = 25           # seconds to wait for a sent message to show, or to fail
STALE = 1800           # an unfinished turn that wrote nothing for this long is not running
IMAGE_LIMIT = 8_000_000
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}")
PR = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
IMAGE_TYPES = {b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif", b"RIFF": "image/webp"}
SANDBOXES = ("read-only", "workspace-write")

config = {}            # set by the server: codex_model, codex_small_model, codex_sandbox
_running = {}          # thread id -> the codex process this server started for it
_lock = threading.RLock()


def owns(session_id):
    return str(session_id).startswith(PREFIX)


def _uuid(session_id):
    found = str(session_id)[len(PREFIX):]
    if not owns(session_id) or not UUID.fullmatch(found):
        raise KeyError(session_id)
    return found


def data(home):
    return home / ".codex"


def _newest(home, stem):
    """Codex numbers its database files by layout version: state_5.sqlite and so on."""
    found = glob.glob(glob.escape(str(data(home))) + "/%s_*.sqlite" % stem)
    numbered = [(int(m.group(1)), p) for p in found for m in [re.search(r"_(\d+)\.sqlite$", p)] if m]
    return Path(max(numbered)[1]) if numbered else None


def installed(home=None):
    home = home or Path.home()
    return _newest(home, "state") is not None


def find_codex(home=None):
    """The program the desktop app ships (it knows the app's newest models), else one on PATH."""
    home = home or Path.home()
    if system.MAC:
        for apps in (Path("/Applications"), home / "Applications"):
            for name in ("ChatGPT.app", "Codex.app"):
                for inside in ("codex-cli/bin/codex", "codex"):
                    found = apps / name / "Contents/Resources" / inside
                    if found.is_file() and os.access(found, os.X_OK):
                        return str(found)
    local = home / ".local/bin" / ("codex.exe" if system.WINDOWS else "codex")
    return shutil.which("codex") or (str(local) if local.is_file() else None)


def _query(home, stem, sql, args=()):
    path = _newest(home, stem)
    if not path:
        return []
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(sql, args)]
        finally:
            db.close()
    except sqlite3.Error:
        return []  # being written, or a layout this does not know


def _state():
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _remember(change):
    with _lock:
        state = _state()
        change(state)
        STORE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        STORE.touch(mode=0o600)
        STORE.write_text(json.dumps(state), encoding="utf-8")


def _note_sent(uuid, text):
    _remember(lambda s: s.setdefault("sent", {}).update(
        {uuid: (s.get("sent", {}).get(uuid, []) + [text])[-50:]}))


def _threads(home):
    """Chats a person started: not Codex's own reviewers or the agents a chat spawned."""
    return [r for r in _query(home, "state", "select * from threads")
            if not r.get("archived") and r.get("thread_source") in (None, "", "user")
            and not str(r.get("source") or "").startswith("{") and UUID.fullmatch(str(r.get("id")))]


def _row(home, session_id):
    uuid = _uuid(session_id)
    found = _query(home, "state", "select * from threads where id = ?", (uuid,))
    if not found:
        raise KeyError(session_id)
    return found[0]


def _opened(home, uuid):
    """Whether another Codex program (usually the app) holds this chat open for writing."""
    if system.WINDOWS:
        return False  # send() finds out from Codex's own refusal
    import fcntl
    try:
        with open(data(home) / "thread-writer-locks" / (uuid + ".lock"), "rb") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(f, fcntl.LOCK_UN)
    except OSError:
        pass
    return False


def _last_turn(home, uuid):
    found = _query(home, "thread_history", "select turn_id, status, error_json, started_at from thread_turns "
                   "where thread_id = ? order by rollout_ordinal desc limit 1", (uuid,))
    return found[0] if found else {}


def _millis(row):
    return int(row.get("updated_at_ms") or (row.get("updated_at") or 0) * 1000)


def _busy(home, uuid, row, turn):
    process = _running.get(uuid)
    if process and process.poll() is None:
        return True
    if turn.get("status") != "inProgress":
        return False
    return _opened(home, uuid) or time.time() - _millis(row) / 1000 < STALE


def _error_text(raw):
    try:
        return str(json.loads(raw).get("message") or "")[:300]
    except (ValueError, TypeError, AttributeError):
        return ""


def _replies(home, uuid, limit):
    found = _query(home, "thread_history", "select item_json from thread_items where thread_id = ? and "
                   "item_type = 'agentMessage' order by rollout_ordinal desc limit ?", (uuid, limit))
    out = []
    for row in found:
        try:
            out.append(str(json.loads(row["item_json"]).get("text") or "").strip())
        except (ValueError, AttributeError):
            continue
    return [t for t in out if t]


def _prs(texts):
    found = {}
    for text in reversed(texts):
        for repo, number in PR.findall(text):
            url = "https://github.com/%s/pull/%s" % (repo, number)
            found[url] = {"number": int(number), "repo": repo, "url": url, "state": None,
                          "branch": None, "seen": False}
    return list(found.values())[-10:]


def _title(row):
    text = (row.get("name") or row.get("title") or row.get("first_user_message") or "").strip()
    return text.lstrip("# ").split("\n")[0][:80] or "Untitled"


def list_sessions(home=Path.home()):
    state = _state()
    errors = state.get("errors", {})
    out = []
    for row in _threads(home):
        uuid = row["id"]
        turn, replies, at = _last_turn(home, uuid), _replies(home, uuid, 8), _millis(row)
        if not turn:
            continue  # opened but never used
        need = None
        if turn.get("status") == "failed":
            need = _error_text(turn.get("error_json")) or "The last turn failed"
        failed = errors.get(uuid)
        if failed and failed["at"] * 1000 >= at - 5000:
            need = failed["text"]
        out.append({
            "id": PREFIX + uuid, "app": "codex", "title": _title(row), "profile": "Codex",
            "folder": os.path.basename(row.get("cwd") or ""), "model": row.get("model") or None,
            "lastActivityAt": at, "status": "busy" if _busy(home, uuid, row, turn) else "idle",
            "open": _opened(home, uuid), "name": PREFIX + uuid,
            "summary": " ".join(replies[0].split())[:200] if replies else None,
            "needsAction": need, "prs": _prs(replies),
        })
    return sorted(out, key=lambda r: r["lastActivityAt"], reverse=True)


def folder_of(home, session_id):
    return _row(home, session_id).get("cwd") or ""


def version(home, session_id):
    uuid = _uuid(session_id)
    found = _query(home, "thread_history", "select count(*) n, max(rollout_ordinal) o, max(updated_at_ordinal) u "
                   "from thread_items where thread_id = ?", (uuid,))
    seen = found[0] if found else {}
    failed = _state().get("errors", {}).get(uuid, {}).get("at", 0)
    return "%s.%s.%s.%s.%d" % (seen.get("n"), seen.get("o"), seen.get("u"), _last_turn(home, uuid).get("status"), failed)


def _cut(text, limit=TOOL_LIMIT):
    return text if len(text) <= limit else text[:limit] + "\n… (cut)"


def _words(value):
    return value if isinstance(value, str) else json.dumps(value, indent=1)


def _tool(name, given, output=None, error=False):
    return {"role": "tool", "name": name, "input": {k: _cut(_words(v)) for k, v in given.items()},
            "output": None if output is None else _cut(output), "error": error}


def _blocks(item):
    result = item.get("result")
    content = result.get("content") if isinstance(result, dict) else item.get("contentItems")
    return [b for b in content or [] if isinstance(b, dict)]


def _pictures(item):
    """(type, base64) of each picture in one tool result."""
    found = []
    for block in _blocks(item):
        kind, raw = block.get("mimeType"), block.get("data")
        url = str(block.get("imageUrl") or block.get("image_url") or "")
        if url.startswith("data:") and ";base64," in url:
            kind, raw = url[5:].split(";base64,", 1)
        if kind in IMAGE_TYPES.values() and isinstance(raw, str):
            found.append((kind, raw))
    return found


def _picture_file(item):
    """The file an imageView looked at, if it is still there and is not huge."""
    path = Path(str(item.get("path") or "").replace("file://", ""))
    try:
        return path if path.is_file() and path.stat().st_size <= IMAGE_LIMIT else None
    except OSError:
        return None


def _convert(item):
    """The chat items for one history item."""
    kind = item.get("type")
    failed = item.get("status") == "failed"
    if kind == "userMessage":
        parts = item.get("content") or []
        text = "\n".join(p.get("text", "") for p in parts if p.get("type") == "text").strip()
        pictures = sum(p.get("type") in ("image", "localImage") for p in parts)
        if pictures:
            text += "\n\n[%d image(s) attached]" % pictures
        return [{"role": "user", "text": text}]
    if kind in ("agentMessage", "plan"):
        return [{"role": "assistant", "text": str(item.get("text") or "")}]
    if kind == "reasoning":
        said = [s if isinstance(s, str) else s.get("text", "") for s in item.get("summary") or []]
        return [{"role": "thinking", "text": "\n\n".join(said)}]
    if kind == "commandExecution":
        return [_tool("Bash", {"command": item.get("command") or ""}, item.get("aggregatedOutput") or "",
                      failed or item.get("exitCode") not in (None, 0))]
    if kind == "fileChange":
        out = []
        for change in item.get("changes") or []:
            how = change.get("kind")
            how = how.get("type") if isinstance(how, dict) else how
            out.append(_tool("Write" if how == "add" else "Edit", {"file_path": change.get("path") or ""},
                             str(change.get("diff") or ""), failed))
        return out
    if kind in ("mcpToolCall", "dynamicToolCall"):
        name = "mcp__%s__%s" % (item.get("server"), item.get("tool")) if kind == "mcpToolCall" \
            else str(item.get("tool") or "tool")
        given = item.get("arguments")
        said = "\n".join(str(b.get("text") or "") for b in _blocks(item) if b.get("text"))
        said = said or _words(item.get("error") or "")
        call = _tool(name, given if isinstance(given, dict) else {"input": given}, said,
                     failed or bool(item.get("error")) or item.get("success") is False)
        if _pictures(item):
            call["images"], call["call"] = len(_pictures(item)), item.get("id")
        return [call]
    if kind == "webSearch":
        return [_tool("WebSearch", {"query": item.get("query") or ""}, "")]
    if kind == "imageView":
        call = _tool("Read", {"file_path": item.get("path") or ""}, "")
        if _picture_file(item):  # many are temporary screenshots that are gone by now
            call["images"], call["call"] = 1, item.get("id")
        return [call]
    if kind == "subAgentActivity":
        return [_tool("Agent", {"description": item.get("agentPath") or "agent"}, "")]
    return []


def _iso(millis):
    return datetime.datetime.fromtimestamp((millis or 0) / 1000, datetime.timezone.utc).isoformat()


def messages(home, session_id, limit=300):
    uuid = _uuid(session_id)
    state = _state()
    sent = {t.strip() for t in state.get("sent", {}).get(uuid, [])}
    rows = _query(home, "thread_history", "select item_id, turn_id, item_json, created_at_ms from thread_items "
                  "where thread_id = ? order by rollout_ordinal desc limit ?", (uuid, ITEM_LIMIT))[::-1]
    bad = {t["turn_id"]: t for t in _query(home, "thread_history", "select turn_id, error_json, completed_at, "
                                           "started_at from thread_turns where thread_id = ? and status = 'failed'", (uuid,))}
    out = []

    def add(item, key, at):
        if item["role"] != "tool" and not item["text"].strip():
            return
        if item["role"] != "tool":
            item["text"] = item["text"][:TEXT_LIMIT]
        item.update(key=key, at=at)
        out.append(item)

    for number, row in enumerate(rows):
        try:
            found = _convert(json.loads(row["item_json"]))
        except (ValueError, AttributeError, TypeError):
            continue
        for position, item in enumerate(found):
            if item["role"] == "user" and item["text"].strip() in sent:
                item["role"] = "relayed"
            add(item, "%s.%d" % (row["item_id"], position), _iso(row["created_at_ms"]))
        last_of_turn = number + 1 == len(rows) or rows[number + 1]["turn_id"] != row["turn_id"]
        turn = bad.get(row["turn_id"])
        if last_of_turn and turn:
            said = _error_text(turn.get("error_json")) or "the turn failed"
            add({"role": "assistant", "text": "⚠ Codex could not answer: " + said},
                "failed." + row["turn_id"], _iso(row["created_at_ms"]))
    failed = state.get("errors", {}).get(uuid)
    last = datetime.datetime.fromisoformat(out[-1]["at"]).timestamp() if out else 0
    if failed and failed["at"] >= last - 5:
        add({"role": "assistant", "text": "⚠ " + failed["text"]}, "failed.%d" % failed["at"], _iso(failed["at"] * 1000))
    return out[-limit:]


def image(home, session_id, call, index):
    """A picture one tool call returned or looked at, only from that chat's own history."""
    uuid = _uuid(session_id)
    found = _query(home, "thread_history", "select item_json from thread_items where thread_id = ? and item_id = ?",
                   (uuid, call))
    if not found:
        raise KeyError(call)
    item = json.loads(found[0]["item_json"])
    path = _picture_file(item) if item.get("type") == "imageView" and index == 0 else None
    if path:
        raw = path.read_bytes()
        kind = next((v for k, v in IMAGE_TYPES.items() if raw.startswith(k)), None)
        if kind:  # by its first bytes, so only a real picture is ever sent
            return {"type": kind, "data": base64.b64encode(raw).decode()}
    pictures = _pictures(item)
    if 0 <= index < len(pictures):
        return {"type": pictures[index][0], "data": pictures[index][1]}
    raise KeyError(call)


# ---------- agents: chats spawned by a chat ----------

def _children(home, session_id):
    found = _query(home, "state", "select t.* from thread_spawn_edges e join threads t on t.id = e.child_thread_id "
                   "where e.parent_thread_id = ?", (_uuid(session_id),))
    return {r["id"]: r for r in found if UUID.fullmatch(str(r["id"]))}


def agent_count(home, session_id):
    return len(_children(home, session_id))


def _agent(home, row):
    uuid = row["id"]
    said = messages(home, PREFIX + uuid)
    items = []
    for item in said:
        if item["role"] in ("user", "relayed"):
            items.append({"role": "prompt", "text": item["text"]})
        elif item["role"] == "assistant":
            items.append({"role": "reply", "text": item["text"]})
        elif item["role"] == "tool":
            what = next((str(v) for v in item["input"].values()), "")
            items.append({"role": "tool", "name": item["name"], "what": " ".join(what.split())[:120],
                          "error": item["error"]})
    turn = _last_turn(home, uuid)
    busy = _busy(home, uuid, row, turn)
    created = int(row.get("created_at_ms") or (row.get("created_at") or 0) * 1000)
    title = row.get("agent_nickname") or os.path.basename(str(row.get("agent_path") or "")) or _title(row)
    return {"id": uuid, "title": title, "type": row.get("agent_role") or "", "model": row.get("model") or "",
            "status": "running" if busy else "stopped" if turn.get("status") in ("failed", "interrupted") else "done",
            "startedAt": _iso(created), "seconds": max(0, (_millis(row) - created) // 1000),
            "tools": sum(i["role"] == "tool" for i in items)}, items


def agents(home, session_id):
    rows = [_agent(home, r)[0] for r in _children(home, session_id).values()]
    return sorted(rows, key=lambda r: r["startedAt"], reverse=True)


def agent(home, session_id, agent_id):
    row = _children(home, session_id).get(agent_id)
    if not row:
        raise KeyError(agent_id)
    found, items = _agent(home, row)
    return dict(found, items=items[-300:])


# ---------- talking to codex ----------

def _program():
    found = find_codex()
    if not found:
        raise relay.RelayError("The `codex` command was not found. Run `claude-dash doctor`.")
    return found


def _sandbox():
    """What a turn started from the phone may do. Never full access, whatever the config says."""
    asked = config.get("codex_sandbox")
    return asked if asked in SANDBOXES else "workspace-write"


def _short_error(out, err):
    """What went wrong, in one line, without the long links."""
    said = ""
    for line in out.splitlines():
        try:
            event = json.loads(line)
            said = str((event.get("error") or {}).get("message") or (event["type"] == "error" and event["message"]) or said)
        except (ValueError, AttributeError, KeyError, TypeError):
            continue
    if not said:
        lines = [x for x in err.splitlines() if x.strip() and not x.startswith("Reading ")]
        said = lines[-1] if lines else "codex stopped without saying why"
    return re.sub(r"https?://\S+", "", said).replace("Error: ", "").strip()[:300]


def _spawn(arguments, prompt, folder):
    """Start a turn apart from this server, so restarting the server does not cut it short.
    The prompt goes in on standard input, so it can never be read as an option."""
    out, err, said = tempfile.TemporaryFile(), tempfile.TemporaryFile(), tempfile.TemporaryFile()
    said.write(prompt.encode("utf-8"))
    said.seek(0)
    process = subprocess.Popen(
        [_program(), "exec"] + arguments, cwd=folder if folder and os.path.isdir(folder) else str(Path.home()),
        env=system.clean_env(), stdin=said, stdout=out, stderr=err,
        **({"creationflags": 0x08000000 | 0x200} if system.WINDOWS else {"start_new_session": True}))
    said.close()
    return process, out, err


def _read(handle):
    handle.seek(0)
    return handle.read().decode("utf-8", "replace")


def _follow(uuid, process, out, err):
    """Record how a turn ended, once it does."""
    def finish():
        process.wait()
        failed = _short_error(_read(out), _read(err)) if process.returncode else ""
        process.said = failed
        out.close()
        err.close()

        def change(state):
            errors = state.setdefault("errors", {})
            if failed:
                errors[uuid] = {"at": int(time.time()), "text": "Codex could not answer: " + failed}
            else:
                errors.pop(uuid, None)

        _remember(change)
        if _running.get(uuid) is process:
            _running.pop(uuid, None)

    thread = threading.Thread(target=finish, daemon=True)
    thread.start()
    return thread


def _received(home, uuid, text):
    """How many of the user's messages in this chat are exactly this one."""
    rows = _query(home, "thread_history", "select item_json from thread_items where thread_id = ? and "
                  "item_type = 'userMessage' order by rollout_ordinal desc limit 20", (uuid,))
    count = 0
    for row in rows:
        try:
            found = _convert(json.loads(row["item_json"]))[0]["text"]
        except (ValueError, KeyError, IndexError, AttributeError, TypeError):
            continue
        count += found.strip().startswith(text.strip()[:200])
    return count


def _failure(said, delivered):
    error = relay.RelayError("Your message is in the chat, but Codex could not answer: " + said if delivered
                             else "Codex did not take the message: " + said)
    error.delivered = delivered  # so nothing sends it a second time
    return error


def _queue(uuid, text):
    """Hand a message to whichever Codex holds the chat open. It runs it with that app's own settings."""
    try:
        done = subprocess.run([_program(), "queue", "--thread", uuid, "--message=" + text], env=system.clean_env(),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=60, **system.QUIET)
    except subprocess.TimeoutExpired:
        raise relay.RelayError("Timed out. If you were sending, check the session before resending.")
    if done.returncode != 0:
        raise _failure(_short_error(done.stdout, done.stderr), False)
    _note_sent(uuid, text)


def send(session_id, text, home=Path.home()):
    """Continue a chat with this text. Returns once it is in the chat, or queued for it."""
    row = _row(home, session_id)
    uuid = row["id"]
    with _lock:
        mine = _running.get(uuid)
        if mine and mine.poll() is None:
            raise relay.RelayError("Codex is still working on this chat. Use Send later.")
        if _opened(home, uuid):
            return _queue(uuid, text)
        before = _received(home, uuid, text)
        model = config.get("codex_model") or row.get("model")
        process, out, err = _spawn(["resume", "--json", "--skip-git-repo-check", "-c",
                                    'sandbox_mode="%s"' % _sandbox()] + (["-m", model] if model else [])
                                   + [uuid, "-"], text, row.get("cwd"))
        _running[uuid] = process
    _note_sent(uuid, text)
    done = _follow(uuid, process, out, err)
    end, seen = time.time() + CONFIRM, False
    while time.time() < end and process.poll() is None:
        seen = seen or _received(home, uuid, text) > before
        # a refusal (model, quota) comes within seconds of the message landing
        if seen and time.time() > end - CONFIRM + 8:
            return
        time.sleep(0.5)
    if process.poll() is None:
        return  # still working: the chat shows the rest
    done.join(5)
    if process.returncode:
        if "active writer" in str(process.said):  # open elsewhere, where no lock could be seen
            _remember(lambda s: s.get("errors", {}).pop(uuid, None))
            return _queue(uuid, text)
        raise _failure(process.said, seen or _received(home, uuid, text) > before)


def start(text, folder, home=Path.home()):
    """A new chat in this folder. Returns its session id."""
    model = config.get("codex_model")
    before = {r["id"] for r in _threads(home)}
    process, out, err = _spawn(["--json", "--skip-git-repo-check", "-c", 'sandbox_mode="%s"' % _sandbox()]
                               + (["-m", model] if model else []) + ["-"], text, folder)
    end = time.time() + CONFIRM
    while True:
        new = {r["id"] for r in _threads(home)} - before
        uuid = next((u for u in new if _received(home, u, text)), None)
        if uuid or process.poll() is not None or time.time() > end:
            break
        time.sleep(0.5)
    if not uuid:
        if process.poll() is None:
            raise relay.RelayError("Codex is taking long to start. Check the list in a moment.")
        said = _short_error(_read(out), _read(err))
        out.close()
        err.close()
        raise _failure(said, False)
    _running[uuid] = process
    _note_sent(uuid, text)
    _follow(uuid, process, out, err)
    return PREFIX + uuid


def projects(home=Path.home()):
    """Folders that already have chats, newest first."""
    seen = {}
    for row in sorted(_threads(home), key=_millis, reverse=True):
        path = row.get("cwd")
        if path and os.path.isdir(path):
            seen.setdefault(path, True)
    return list(seen)


def ask(system_prompt, prompt, timeout=90):
    """One short question to a small model, for suggestions and loop checks. The turn is not
    saved, runs read-only, and runs in an empty folder."""
    model = config.get("codex_small_model", "gpt-6-luna")
    with tempfile.TemporaryDirectory() as empty:
        answer = Path(empty) / "answer.txt"
        for chosen in (["-m", model] if model else [], []):  # the small model may not be offered
            try:
                done = subprocess.run(
                    [_program(), "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
                     "-c", 'model_reasoning_effort="low"', "-o", str(answer)] + chosen + ["-"],
                    cwd=empty, env=system.clean_env(), input=system_prompt + "\n\n" + prompt, capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=timeout, **system.QUIET)
            except subprocess.TimeoutExpired:
                raise relay.RelayError("Timed out waiting for Codex.")
            if done.returncode == 0 and answer.is_file() and answer.read_text(encoding="utf-8").strip():
                return answer.read_text(encoding="utf-8").strip()
            if not chosen:
                break
    raise relay.RelayError("Codex could not answer: " + _short_error(done.stdout, done.stderr))


def signed_in():
    """(whether codex is logged in, what it said)."""
    try:
        done = subprocess.run([_program(), "login", "status"], env=system.clean_env(), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=45, **system.QUIET)
    except (OSError, subprocess.TimeoutExpired, relay.RelayError) as error:
        return False, str(error)
    said = (done.stdout + done.stderr).strip()
    return done.returncode == 0, said.split("\n")[-1][:200]


def _limits(path):
    """The last rate limits written into one rollout file, as (when written, limits)."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - TAIL_BYTES))
            lines = f.read().split(b"\n")
    except OSError:
        return None
    for line in reversed(lines):
        if b'"rate_limits"' not in line:
            continue
        try:
            entry = json.loads(line)
            limits = entry["payload"]["rate_limits"]
            if limits and limits.get("primary"):
                return entry.get("timestamp") or "", limits
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return None


def usage(home, session_id):
    """The plan's limits, as Codex last wrote them down after a turn."""
    row = _row(home, session_id)
    recent = sorted(_query(home, "state", "select rollout_path, updated_at from threads"),
                    key=lambda r: r["updated_at"] or 0, reverse=True)[:15]
    readings = [r for r in map(_limits, {str(x["rollout_path"]) for x in recent}) if r]
    windows = []
    if readings:
        at, limits = max(readings, key=lambda r: r[0])
        for window in (limits.get("primary"), limits.get("secondary")):
            if not window:
                continue
            reset = window.get("resets_at") or 0
            minutes = window.get("window_minutes") or 0
            label = "5-hour limit" if minutes == 300 else "Weekly · all models" if minutes == 10080 \
                else "%d-hour limit" % (minutes // 60)
            current = reset > time.time()  # past its reset, the old figure says nothing
            written = int(datetime.datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp() * 1000) if at else None
            windows.append({"label": label, "percent": round(window.get("used_percent") or 0) if current else None,
                            "resets": _when(reset) if current else "", "at": written if current else None})
    return {"account": "Codex", "profile": "Codex", "windows": windows, "model": row.get("model")}


def _when(epoch):
    """"Jan 2, 2027 at 9:30pm", the shape the reset times are read back from."""
    t = datetime.datetime.fromtimestamp(epoch)
    return "%s %d, %d at %d:%02d%s" % (t.strftime("%b"), t.day, t.year, t.hour % 12 or 12, t.minute,
                                       "am" if t.hour < 12 else "pm")
