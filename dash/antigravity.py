"""Google Antigravity sessions: read from the files Antigravity keeps, prompted with its own
`agy` command.

Ids carry an "agy:" prefix so they can never be taken for a Claude session. Nothing under
~/.gemini is ever written by this file, and no token or login file is read."""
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
import urllib.parse
import urllib.request
from pathlib import Path

from dash import relay, system

PREFIX = "agy:"
STORE = Path.home() / ".claude-dash/antigravity.json"
TAIL_BYTES = 3_000_000
TEXT_LIMIT = 20_000
TOOL_LIMIT = 4_000
CONFIRM = 25          # seconds to wait for a sent message to show, or to fail
TURN_LIMIT = "2h"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}")
REQUEST = re.compile(r"<USER_REQUEST>\n?(.*?)\n?</USER_REQUEST>", re.S)
STAMPS = re.compile(r"\A(?:(?:Created|Completed) At: [^\n]*\n)+")
PR = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
_MODEL_SCOPE = (
    r"aiplatform|vertex\s*ai|endpoints?\.predict|cloudcode|generativelanguage|"
    r"generatecontent|model\s+(?:access|endpoint|predict)"
)
_DENIED = (
    r"PERMISSION_DENIED|permission\b.{0,40}\bdenied|does not have permission|"
    r"\b403\b.{0,40}(?:forbidden|permission|access)"
)
PERMISSION_ERROR = re.compile(
    r"aiplatform\.endpoints\.predict|aiplatform\.googleapis\.com|roles/aiplatform\.|"
    r"(?:%s).{0,120}(?:%s)|(?:%s).{0,120}(?:%s)" % (_DENIED, _MODEL_SCOPE, _MODEL_SCOPE, _DENIED),
    re.I | re.S,
)
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")

config = {}           # set by the server: antigravity_model, antigravity_flags
_running = {}         # conversation uuid -> the agy process this server started for it
_lock = threading.RLock()
_extras = {}          # uuid -> (transcript stamp, (last reply, pull requests, model))


def owns(session_id):
    return str(session_id).startswith(PREFIX)


def _uuid(session_id):
    found = str(session_id)[len(PREFIX):]
    if not owns(session_id) or not UUID.fullmatch(found):
        raise KeyError(session_id)
    return found


def data(home):
    return home / ".gemini/antigravity"


def find_agy(home=None):
    home = home or Path.home()
    mine = home / ".gemini/bin" / ("agy.exe" if system.WINDOWS else "agy")
    return str(mine) if mine.is_file() else shutil.which("agy")


def installed(home=None):
    home = home or Path.home()
    return (data(home) / "conversation_summaries.db").is_file()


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


def _rows(home):
    """Every conversation in Antigravity's own index."""
    path = data(home) / "conversation_summaries.db"
    if not path.is_file():
        return []
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute("select * from conversation_summaries")]
        finally:
            db.close()
    except sqlite3.Error:
        return []  # being written, or a layout this does not know


def _millis(text):
    try:
        return int(datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return 0


def _folder(row):
    try:
        uri = json.loads(row.get("workspace_uris") or "[]")[0]
        return urllib.request.url2pathname(urllib.parse.urlsplit(uri).path)
    except (ValueError, IndexError, TypeError, AttributeError):
        return ""


def _transcript(home, uuid):
    return data(home) / "brain" / uuid / ".system_generated/logs/transcript.jsonl"


def _steps(path, whole=False):
    try:
        with open(path, "rb") as f:
            if not whole:
                f.seek(max(0, os.path.getsize(path) - TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").split("\n")
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            step = json.loads(line)
        except ValueError:
            continue  # cut by the tail, or still being written
        if isinstance(step, dict):
            found.append(step)
    return found


def _opened(home, uuid):
    """Whether an Antigravity window on the computer has this conversation open."""
    if system.WINDOWS:
        return False
    import fcntl
    try:
        with open(data(home) / "presence" / (uuid + ".lock"), "rb") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(f, fcntl.LOCK_UN)
    except OSError:
        pass
    return False


def _extra(home, uuid):
    """(last reply, pull requests, model) from a transcript, re-read only when it changes."""
    path = _transcript(home, uuid)
    try:
        stat = path.stat()
    except OSError:
        return "", [], ""
    stamp = (str(path), stat.st_mtime_ns, stat.st_size)
    if uuid in _extras and _extras[uuid][0] == stamp:
        return _extras[uuid][1]
    reply, model, prs = "", "", {}
    for step in _steps(path):
        model = step.get("model") or model
        content = str(step.get("content") or "")
        if step.get("type") == "PLANNER_RESPONSE" and content.strip():
            reply = content.strip()
        if step.get("source") == "MODEL":
            for repo, number in PR.findall(content):
                url = "https://github.com/%s/pull/%s" % (repo, number)
                prs[url] = {"number": int(number), "repo": repo, "url": url, "state": None,
                            "branch": None, "seen": False}
    found = reply, list(prs.values())[-10:], model
    _extras[uuid] = (stamp, found)
    return found


def _busy(row):
    process = _running.get(row["conversation_id"])
    if process and process.poll() is None:
        return True
    return bool(row.get("not_fully_idle")) or row.get("status") in (
        "CASCADE_RUN_STATUS_RUNNING", "CASCADE_RUN_STATUS_BUSY", "CASCADE_RUN_STATUS_CANCELING")


def _title(row):
    lines = (row.get("title") or row.get("preview") or "").strip().lstrip("# ").split("\n")
    return lines[0][:80] or "Untitled"


def list_sessions(home=Path.home()):
    rows = _rows(home)
    if not rows:
        return []
    state = _state()
    made, errors = set(state.get("made", [])), state.get("errors", {})
    out = []
    for row in rows:
        uuid = row.get("conversation_id") or ""
        inner = row.get("non_top_level") or row.get("parent_conversation_id")
        if not UUID.fullmatch(uuid) or (inner and uuid not in made) or not _transcript(home, uuid).is_file():
            continue  # older conversations have no transcript to show
        reply, prs, model = _extra(home, uuid)
        at = _millis(row.get("last_modified_time"))
        busy = _busy(row)
        need = "Waiting for your approval at the computer" if row.get("has_waiting_steps") else None
        failed = errors.get(uuid)
        if failed and failed["at"] * 1000 >= at - 5000:
            need = need or _error_text(failed["text"])
        out.append({
            "id": PREFIX + uuid, "app": "antigravity", "title": _title(row), "profile": "Antigravity",
            "folder": os.path.basename(_folder(row)), "model": model or None, "lastActivityAt": at,
            "status": "busy" if busy else "waiting" if row.get("has_waiting_steps") else "idle",
            "open": _opened(home, uuid), "name": PREFIX + uuid,
            "summary": " ".join(reply.split())[:200] or None, "needsAction": need, "prs": prs,
        })
    return sorted(out, key=lambda r: r["lastActivityAt"], reverse=True)


def _row(home, session_id):
    uuid = _uuid(session_id)
    found = next((r for r in _rows(home) if r.get("conversation_id") == uuid), None)
    if not found:
        raise KeyError(session_id)
    return found


def folder_of(home, session_id):
    return _folder(_row(home, session_id))


def version(home, session_id):
    path = _transcript(home, _uuid(session_id))
    failed = _state().get("errors", {}).get(_uuid(session_id), {}).get("at", 0)
    try:
        return "%d.%d" % (path.stat().st_size, failed)
    except OSError:
        return "0.%d" % failed


def _value(raw):
    """Tool arguments are stored as JSON inside strings."""
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return raw


def _cut(text, limit=TOOL_LIMIT):
    return text if len(text) <= limit else text[:limit] + "\n… (cut)"


# Antigravity's tools under the names the page already knows how to label
TOOLS = {"run_command": ("Bash", {"CommandLine": "command", "toolSummary": "description"}),
         "read_file": ("Read", {"Path": "file_path"}),
         "write_file": ("Write", {"Path": "file_path", "Content": "content"}),
         "edit_file": ("Edit", {"Path": "file_path", "Target": "old_string", "Replacement": "new_string"}),
         "search_web": ("WebSearch", {"query": "query"})}


def _call(call):
    name, renames = TOOLS.get(call.get("name"), (call.get("name") or "tool", {}))
    given = {}
    for key, raw in (call.get("args") or {}).items():
        value = _value(raw)
        given[renames.get(key, key)] = _cut(value if isinstance(value, str) else json.dumps(value, indent=1))
    return {"role": "tool", "name": name, "input": given, "output": None, "error": False}


def _plan_steps(call):
    try:
        steps = _value((call.get("args") or {}).get("steps"))
        return [{"text": str(s["title"]), "status": s.get("status") or "pending"} for s in steps]
    except (KeyError, TypeError, AttributeError):
        return []


def _pictures(step):
    return [m for m in step.get("media") or [] if isinstance(m, dict) and m.get("mime_type") in IMAGE_TYPES]


def messages(home, session_id, limit=300):
    uuid = _uuid(session_id)
    state = _state()
    sent = {t.strip() for t in state.get("sent", {}).get(uuid, [])}
    out, waiting, plan = [], [], None
    for number, step in enumerate(_steps(_transcript(home, uuid))):
        kind, content = step.get("type"), str(step.get("content") or "")
        at, index = step.get("created_at"), step.get("step_index", number)
        added = []
        if kind == "USER_INPUT":
            found = REQUEST.search(content)
            text = (found.group(1) if found else content).strip()
            if _pictures(step):
                text += "\n\n[%d image(s) attached]" % len(_pictures(step))
            added.append({"role": "relayed" if text in sent else "user", "text": text[:TEXT_LIMIT]})
            waiting, plan = [], None
        elif kind == "PLANNER_RESPONSE":
            added.append({"role": "thinking", "text": str(step.get("thinking") or "")[:TEXT_LIMIT]})
            added.append({"role": "assistant", "text": content[:TEXT_LIMIT]})
            waiting = []
            for call in step.get("tool_calls") or []:
                if call.get("name") == "update_steps" and _plan_steps(call):
                    if plan:
                        out.remove(plan)
                    plan = {"role": "plan", "intro": "", "steps": _plan_steps(call),
                            "key": plan["key"] if plan else "%s.plan" % index, "at": at}
                    out.append(plan)
                    waiting.append(None)
                elif call.get("name") in ("update_focus", "update_steps"):
                    waiting.append(None)  # bookkeeping: takes a result, shows nothing
                else:
                    item = _call(call)
                    waiting.append(item)
                    added.append(item)
        elif kind == "ERROR_MESSAGE":
            raw = str(step.get("error") or content)
            text = _explain_error(_clean_error(raw)) if PERMISSION_ERROR.search(raw) else raw
            added.append({"role": "assistant", "text": "⚠ " + text[:600]})
        elif step.get("source") == "MODEL" and waiting:
            item = waiting.pop(0)
            if item:
                item["output"] = _cut(STAMPS.sub("", content or str(step.get("error") or "")))
                item["error"] = step.get("status") == "ERROR"
                if _pictures(step):
                    item["images"], item["call"] = len(_pictures(step)), "s%s" % index
        for position, item in enumerate(added):
            if item["role"] != "tool" and not item["text"].strip():
                continue
            item.update(key="%s.%d" % (index, position), at=at)
            out.append(item)
    failed = state.get("errors", {}).get(uuid)
    last = _millis(out[-1]["at"]) / 1000 if out else 0
    if failed and failed["at"] >= last - 5:
        out.append({"role": "assistant", "text": "⚠ " + _error_text(failed["text"]), "key": "failed.%d" % failed["at"],
                    "at": datetime.datetime.fromtimestamp(failed["at"], datetime.timezone.utc).isoformat()})
    return out[-limit:]


def image(home, session_id, call, index):
    """A picture a tool returned, only from that conversation's own folder."""
    import base64
    uuid = _uuid(session_id)
    own = (data(home) / "brain" / uuid).resolve()
    for step in _steps(_transcript(home, uuid), whole=True):
        if "s%s" % step.get("step_index") != call:
            continue
        found = _pictures(step)
        if 0 <= index < len(found):
            path = Path(str(found[index].get("uri", "")).replace("file://", "")).resolve()
            if own in path.parents and path.is_file():
                return {"type": found[index]["mime_type"],
                        "data": base64.b64encode(path.read_bytes()).decode()}
    raise KeyError(call)


# ---------- agents: conversations started by a conversation ----------

def _children(home, session_id):
    uuid = _uuid(session_id)
    return {r["conversation_id"]: r for r in _rows(home) if r.get("parent_conversation_id") == uuid}


def agent_count(home, session_id):
    return len(_children(home, session_id))


def _agent(home, row):
    uuid = row["conversation_id"]
    steps = _steps(_transcript(home, uuid))
    items = []
    for item in messages(home, PREFIX + uuid):
        if item["role"] in ("user", "relayed"):
            items.append({"role": "prompt", "text": item["text"]})
        elif item["role"] == "assistant":
            items.append({"role": "reply", "text": item["text"]})
        elif item["role"] == "tool":
            what = next((str(v) for v in item["input"].values()), "")
            items.append({"role": "tool", "name": item["name"], "what": " ".join(what.split())[:120],
                          "error": item["error"]})
    first, last = (steps[0].get("created_at"), steps[-1].get("created_at")) if steps else (None, None)
    return {"id": uuid, "title": _title(row), "type": row.get("agent_name") or "",
            "model": _extra(home, uuid)[2], "status": "running" if _busy(row) else "done",
            "startedAt": first, "seconds": max(0, (_millis(last) - _millis(first)) // 1000),
            "tools": sum(i["role"] == "tool" for i in items)}, items


def agents(home, session_id):
    rows = [_agent(home, r)[0] for r in _children(home, session_id).values()]
    return sorted(rows, key=lambda r: r["startedAt"] or "", reverse=True)


def agent(home, session_id, agent_id):
    row = _children(home, session_id).get(agent_id)
    if not row:
        raise KeyError(agent_id)
    found, items = _agent(home, row)
    return dict(found, items=items[-300:])


# ---------- talking to agy ----------

def _program():
    found = find_agy()
    if not found:
        raise relay.RelayError("Antigravity's `agy` command was not found. Run `claude-dash doctor`.")
    return found


def _clean_error(text):
    return re.sub(r"\s*Remediate access.*|https?://\S+", "", str(text).replace("error: ", ""), flags=re.S).strip()[:300]


def _explain_error(said):
    if "no model access" in said.lower() or not PERMISSION_ERROR.search(said):
        return said
    return (
        "This Google account or project has no model access (%s). "
        "Sign in again with `agy logout` then `agy login` using an account or project with access, "
        "or ask your project admin for the Vertex AI User role (roles/aiplatform.user)." % said
    )


def _error_text(text):
    prefix = "Antigravity could not answer: "
    if text.startswith(prefix):
        return prefix + _explain_error(text[len(prefix):])
    return _explain_error(text)


def _json_result(line):
    """Parse a JSON object line, tolerating a leading warning prefix from `agy`."""
    try:
        parsed = json.loads(line)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        brace = line.find("{")
        if brace == -1:
            return None
        try:
            parsed = json.loads(line[brace:])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None


def _short_error(out, err):
    """What went wrong, in one line, without the long links."""
    said = ""
    for line in out.splitlines():
        parsed = _json_result(line)
        if parsed and parsed.get("error"):
            said = str(parsed["error"])
    lines = [x for x in err.splitlines() if x.strip() and not x.startswith("AGY_ERROR")]
    said = said or (lines[-1] if lines else "agy stopped without saying why")
    return _clean_error(said)


def _allow_rules(commands):
    """Turn config antigravity_allow_commands into agy permissions.allow rules."""
    if not isinstance(commands, (list, tuple)):
        return []
    rules = []
    for raw in commands:
        if not isinstance(raw, str):
            continue
        item = raw.strip()
        if not item:
            continue
        if item.startswith("command(") and item.endswith(")"):
            rules.append(item)
        elif system.WINDOWS:
            # Windows disables prefix matching on command(...); full-string RE2 regex
            # matches arguments while excluding shell chaining, substitution and redirects. Parentheses
            # too: PowerShell runs what is inside them first.
            if re.search(r"[;&|`$<>\r\n()]", item):
                continue
            rules.append(r"command(regex:^%s(\s[^;&|`$<>\r\n()]*)?$)" % re.escape(item))
        else:
            rules.append("command(%s)" % item)
    return rules


def _denial_error(out):
    """Explain headless tool refusals when agy exits 0 with denied_actions."""
    denied = []
    for line in out.splitlines():
        parsed = _json_result(line)
        actions = parsed.get("denied_actions") if parsed else None
        if not isinstance(actions, list):
            continue
        for item in actions:
            name = str((item.get("display_name") or item.get("action") or "tool") if isinstance(item, dict) else item)
            if name and name not in denied:
                denied.append(name)
    if not denied:
        return ""
    return (
        "Antigravity blocked %s because headless mode cannot prompt for approval. "
        'Add the CLI names you want to allow (e.g. ["gh", "az"]) under '
        '"antigravity_allow_commands" in ~/.claude-dash/config.json, then run `claude-dash start`.'
        % ", ".join(denied)
    )


def _command(arguments, folder):
    """Start agy on the desktop app's conversations, apart from this server so that restarting
    the server does not cut a turn short."""
    out, err = tempfile.TemporaryFile(), tempfile.TemporaryFile()
    extra = [str(x) for x in config.get("antigravity_flags") or []]
    allow = _allow_rules(config.get("antigravity_allow_commands"))
    if allow and not any(x == "--settings" or x.startswith("--settings=") for x in extra):
        extra += ["--settings", json.dumps({"permissions": {"allow": allow}})]
    env = system.clean_env()
    process = subprocess.Popen(
        [_program(), "--app_data_dir=antigravity", "--output-format", "json", "--print-timeout", TURN_LIMIT]
        + extra + arguments,
        cwd=folder if folder and os.path.isdir(folder) else str(Path.home()), env=env,
        stdin=subprocess.DEVNULL, stdout=out, stderr=err,
        **({"creationflags": 0x08000000 | 0x200} if system.WINDOWS else {"start_new_session": True}))
    return process, out, err


def _read(handle):
    handle.seek(0)
    return handle.read().decode("utf-8", "replace")


def _follow(uuid, process, out, err):
    """Record how a turn ended, once it does."""
    def finish():
        process.wait()
        out_text, err_text = _read(out), _read(err)
        failed = _short_error(out_text, err_text) if process.returncode else _denial_error(out_text)
        process.said = failed
        out.close()
        err.close()

        def change(state):
            errors = state.setdefault("errors", {})
            if failed:
                errors[uuid] = {"at": int(time.time()), "text": "Antigravity could not answer: " + _explain_error(failed)}
            else:
                errors.pop(uuid, None)

        _remember(change)
        if _running.get(uuid) is process:
            _running.pop(uuid, None)

    thread = threading.Thread(target=finish, daemon=True)
    thread.start()
    return thread


def _received(home, uuid, text, after):
    """Whether the message is now in the transcript, beyond the first `after` bytes."""
    try:
        with open(_transcript(home, uuid), "rb") as f:
            f.seek(after)
            added = f.read().decode("utf-8", "replace")
    except OSError:
        return False
    for line in added.split("\n"):
        try:
            step = json.loads(line)
        except ValueError:
            continue
        if step.get("type") == "USER_INPUT" and text.strip()[:200] in str(step.get("content")):
            return True
    return False


def _failure(said, delivered):
    explained = _explain_error(said)
    error = relay.RelayError(
        "Your message is in the chat, but Antigravity could not answer: " + explained if delivered
        else "Antigravity did not take the message: " + explained)
    error.delivered = delivered  # so nothing sends it a second time
    return error


def send(session_id, text, home=Path.home()):
    """Continue a conversation with this text. Returns once it is in the chat."""
    row = _row(home, session_id)
    uuid = row["conversation_id"]
    with _lock:
        if _busy(row):
            raise relay.RelayError("Antigravity is still working on this chat. Use Send later.")
        try:
            before = _transcript(home, uuid).stat().st_size
        except OSError:
            before = 0
        model = config.get("antigravity_model") or _extra(home, uuid)[2]
        process, out, err = _command((["--model", model] if model else [])
                                     + ["--conversation", uuid, "--prompt=" + text], _folder(row))
        _running[uuid] = process
    _remember(lambda s: s.setdefault("sent", {}).update(
        {uuid: (s.get("sent", {}).get(uuid, []) + [text])[-50:]}))
    done = _follow(uuid, process, out, err)
    end, seen = time.time() + CONFIRM, False
    while time.time() < end and process.poll() is None:
        seen = seen or _received(home, uuid, text, before)
        # a refusal (no access, no quota) comes within seconds of the message landing
        if seen and time.time() > end - CONFIRM + 8:
            return
        time.sleep(0.5)
    if process.poll() is None:
        return  # still starting or working: the chat shows the rest
    done.join(5)
    if process.returncode or getattr(process, "said", ""):
        raise _failure(process.said, seen or _received(home, uuid, text, before))


def start(text, folder, home=Path.home()):
    """A new conversation in this folder. Returns its session id."""
    brain = data(home) / "brain"
    before = set(os.listdir(brain)) if brain.is_dir() else set()
    model = config.get("antigravity_model")
    process, out, err = _command((["--model", model] if model else [])
                                 + ["--add-dir", folder, "--prompt=" + text], folder)
    end = time.time() + CONFIRM
    while True:
        new = (set(os.listdir(brain)) if brain.is_dir() else set()) - before
        uuid = next((u for u in new if UUID.fullmatch(u) and _received(home, u, text, 0)), None)
        if uuid or process.poll() is not None or time.time() > end:
            break
        time.sleep(0.5)
    if not uuid:
        if process.poll() is None:
            raise relay.RelayError("Antigravity is taking long to start. Check the list in a moment.")
        said = _short_error(_read(out), _read(err))
        out.close()
        err.close()
        raise _failure(said, False)
    _running[uuid] = process
    _remember(lambda s: (s.setdefault("made", []).append(uuid),
                         s.setdefault("sent", {}).update({uuid: [text]})))
    _follow(uuid, process, out, err)
    return PREFIX + uuid


def projects(home=Path.home()):
    """Folders that already have chats, newest first."""
    seen = {}
    for row in sorted(_rows(home), key=lambda r: str(r.get("last_modified_time")), reverse=True):
        path = _folder(row)
        if path and os.path.isdir(path):
            seen.setdefault(path, True)
    return list(seen)


def ask(system_prompt, prompt, timeout=90):
    """One short question to a model, for suggestions and loop checks. Uses agy's own command-line
    data folder, so it never appears among the desktop app's conversations."""
    model = config.get("antigravity_model")
    with tempfile.TemporaryDirectory() as empty:
        try:
            done = subprocess.run(
                [_program(), "--mode", "plan", "--output-format", "json"]
                + (["--model", model] if model else []) + ["--prompt=" + system_prompt + "\n\n" + prompt],
                cwd=empty, env=system.clean_env(), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout, **system.QUIET)
        except subprocess.TimeoutExpired:
            raise relay.RelayError("Timed out waiting for Antigravity.")
    for line in done.stdout.splitlines():
        try:
            said = str(json.loads(line).get("response") or "").strip()
        except (ValueError, AttributeError):
            continue
        if said:
            return said
    raise relay.RelayError("Antigravity could not answer: " + _short_error(done.stdout, done.stderr))


def list_models():
    """(whether agy answers for a signed-in account, model ids, what it said on failure)."""
    try:
        done = subprocess.run([_program(), "models"], env=system.clean_env(), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=45, **system.QUIET)
    except (OSError, subprocess.TimeoutExpired, relay.RelayError) as error:
        return False, [], str(error)
    ids = [line.split("\t", 1)[0].strip() for line in done.stdout.splitlines() if "\t" in line]
    ids = [m for m in ids if m]
    if done.returncode == 0 and ids:
        return True, ids, ""
    return False, [], _short_error("", done.stderr or done.stdout)


def signed_in():
    """(whether agy answers for a signed-in account, what it said)."""
    ok, _, said = list_models()
    return ok, said


def _pick_probe_model(models, preferred=None):
    """Choose the configured model, or the lightest available one to save quota."""
    if preferred:
        return preferred
    for test in (lambda m: "lite" in m, lambda m: m.endswith("-low"),
                 lambda m: "flash" in m or "helium" in m):
        found = next((m for m in models if test(m.lower())), None)
        if found:
            return found
    return models[0] if models else ""


def _clean_conversation(uuid):
    """Delete a temporary CLI probe chat through agy itself. Never writes to ~/.gemini."""
    if not uuid or not UUID.fullmatch(uuid):
        return
    try:
        subprocess.run([_program(), "conversations", "clean", "--yes", uuid], env=system.clean_env(),
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=30, **system.QUIET)
    except (OSError, subprocess.TimeoutExpired, relay.RelayError):
        pass


def check_model(models=None, model=None, timeout=45):
    """Send one tiny probe prompt through agy's CLI data folder and remove the test chat.
    Returns ('ok', ''), ('no_access', reason), or ('error', reason)."""
    chosen = _pick_probe_model(models or [], model or config.get("antigravity_model"))
    conv_id = ""
    try:
        args = [_program(), "--mode", "plan", "--output-format", "json", "--print-timeout", "30s"]
        if chosen:
            args += ["--model", chosen]
        args.append("--prompt=Reply with ok")
        with tempfile.TemporaryDirectory() as empty:
            done = subprocess.run(
                args, cwd=empty, env=system.clean_env(), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, **system.QUIET)
    except subprocess.TimeoutExpired as error:
        raw = error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
        for line in raw.splitlines():
            parsed = _json_result(line)
            if parsed and parsed.get("conversation_id"):
                conv_id = str(parsed["conversation_id"])
        return "error", "Timed out waiting for a reply from Antigravity."
    except (OSError, relay.RelayError) as error:
        return "error", str(error)
    else:
        status, response = "", ""
        for line in done.stdout.splitlines():
            parsed = _json_result(line)
            if not parsed:
                continue
            if parsed.get("conversation_id"):
                conv_id = str(parsed["conversation_id"])
            status = str(parsed.get("status") or status)
            response = str(parsed.get("response") or response)
        if done.returncode == 0 and status.upper() != "ERROR" and (status.upper() == "SUCCESS" or response.strip()):
            return "ok", ""
        said = _short_error(done.stdout, done.stderr)
        return ("no_access" if PERMISSION_ERROR.search(said) else "error"), said
    finally:
        if conv_id:
            _clean_conversation(conv_id)


_quota = {"next": 0, "text": ""}


def usage(home, session_id):
    """What `agy usage` says, shown as it is."""
    uuid = _uuid(session_id)
    if time.time() >= _quota["next"]:
        _quota["next"] = time.time() + 300
        try:
            done = subprocess.run([_program(), "usage"], env=system.clean_env(), stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=30, **system.QUIET)
            said = done.stdout.strip() if done.returncode == 0 else _short_error(done.stdout, done.stderr)
            _quota["text"] = said[:2000]
        except (OSError, subprocess.TimeoutExpired, relay.RelayError):
            _quota["text"] = "Quota could not be read."
    return {"account": "Antigravity", "profile": "Antigravity", "windows": [],
            "model": _extra(home, uuid)[2], "text": _quota["text"]}
