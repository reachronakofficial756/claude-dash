"""Read Claude desktop Code sessions from local files. Never writes."""
import glob
import json
import os
import plistlib
from pathlib import Path

from dash import antigravity, codex, system

TAIL_BYTES = 3_000_000
TEXT_LIMIT = 20_000
TOOL_LIMIT = 4_000


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _running(home):
    """Running sessions keyed by desktop session id."""
    out = {}
    for path in glob.glob(str(home / ".claude/sessions/*.json")):
        data = _load(path)
        if data and system.alive(data.get("pid")):
            out[data.get("hostSessionId")] = data
    return out


def profiles(home):
    """(data folder, short name, account email) for every desktop profile.

    Plain profiles are Claude and Claude-<name>. claude-desktop-twins (cdt) keeps its own
    folders and records each account's email in a small plist."""
    out = []
    for support in system.data_roots(home):
        for path in sorted(glob.glob(glob.escape(str(support)) + "/Claude*")):
            folder = Path(path).name
            out.append((Path(path), folder[len("Claude-"):] if folder.startswith("Claude-") else "Main", ""))
        accounts = glob.escape(str(support)) + "/claude-desktop-twins/accounts/*.plist"
        for path in sorted(glob.glob(accounts)):
            try:
                with open(path, "rb") as f:
                    account = plistlib.load(f)
                label = account["Label"]
                out.append((Path(account["DataDir"]), label.split("@")[0], label))
            except (OSError, ValueError, KeyError, plistlib.InvalidFileException):
                continue
    return out


def _records(home):
    """Session files from every profile. A session seen twice (Windows can mirror the
    app's folder) is listed once, as its most recently used copy."""
    found = {}
    for folder, name, _ in profiles(home):
        pattern = Path(glob.escape(str(folder))) / "claude-code-sessions/*/*/local_*.json"
        for path in glob.glob(str(pattern)):
            data = _load(path)
            if not data or not data.get("sessionId"):
                continue
            old = found.get(data["sessionId"])
            if not old or (data.get("lastActivityAt") or 0) > (old.get("lastActivityAt") or 0):
                found[data["sessionId"]] = dict(data, profile=name, org=Path(path).parent.name)
    return [d for d in found.values() if not d.get("isArchived")]


def _pr(raw):
    return {"number": raw.get("prNumber"), "repo": raw.get("repo"), "url": raw.get("url"),
            "state": raw.get("state"), "branch": raw.get("branch"), "seen": bool(raw.get("onlySeen"))}


def list_sessions(home=Path.home()):
    running = _running(home)
    rows = []
    for data in _records(home):
        live = running.get(data["sessionId"], {})
        summary = data.get("postTurnSummary") or {}
        rows.append({
            "id": data["sessionId"],
            "title": data.get("title") or "Untitled",
            "profile": data["profile"],
            "folder": os.path.basename(data.get("cwd") or ""),
            "model": data.get("model"),
            "lastActivityAt": data.get("lastActivityAt") or 0,
            "status": live.get("status", "stopped"),
            "name": live.get("name"),
            "summary": summary.get("status_detail"),
            "needsAction": summary.get("needs_action"),
            "prs": [_pr(p) for p in data.get("prs") or [] if isinstance(p, dict)],
            "app": "claude",
        })
    rows += antigravity.list_sessions(home)
    rows += codex.list_sessions(home)
    return sorted(rows, key=lambda r: r["lastActivityAt"], reverse=True)


def account_of(home, session_id):
    """(organisation id, profile name) a session belongs to."""
    for data in _records(home):
        if data["sessionId"] == session_id:
            return data["org"], data["profile"]
    raise KeyError(session_id)


def folder_of(home, session_id):
    """The full project folder of a session."""
    if antigravity.owns(session_id):
        return antigravity.folder_of(home, session_id)
    if codex.owns(session_id):
        return codex.folder_of(home, session_id)
    for data in _records(home):
        if data["sessionId"] == session_id:
            return data.get("cwd") or ""
    raise KeyError(session_id)


def _transcript_path(home, session_id):
    for data in _records(home):
        if data["sessionId"] == session_id:
            cli_id = data.get("cliSessionId")
            if not cli_id:
                return None
            found = glob.glob(str(home / ".claude/projects/*" / (glob.escape(cli_id) + ".jsonl")))
            return max(found, key=os.path.getmtime) if found else None
    raise KeyError(session_id)


def _cut(text, limit):
    return text if len(text) <= limit else text[:limit] + "\n… (cut)"


def _result_text(content):
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        parts.append(block.get("text", "") if block.get("type") == "text" else "[%s]" % block.get("type"))
    return "\n".join(parts)


def _parse(entry):
    """Yield the items worth showing for one transcript entry."""
    kind = entry.get("type")
    if kind not in ("user", "assistant") or entry.get("isSidechain"):
        return
    # the summary written when a long chat is compacted is for Claude, not the reader
    if entry.get("isCompactSummary") or entry.get("isVisibleInTranscriptOnly"):
        return
    origin = entry.get("origin") or {}
    if origin.get("senderTaskId") or origin.get("handback"):
        return  # an agent reporting back: shown in the Agents window, not in the chat
    if origin.get("kind") == "peer":
        yield {"role": "relayed", "text": origin.get("body") or ""}
        return
    if entry.get("isMeta") or origin.get("kind", "human") != "human":
        return
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    for block in content or []:
        if block.get("type") == "text":
            yield {"role": kind, "text": block.get("text") or ""}
        elif block.get("type") == "thinking":
            yield {"role": "thinking", "text": block.get("thinking") or ""}
        elif block.get("type") == "tool_use":
            given = block.get("input") or {}
            yield {"role": "tool", "name": block.get("name") or "tool", "callId": block.get("id"),
                   "input": {k: _cut(v if isinstance(v, str) else json.dumps(v, indent=1),
                                     TEXT_LIMIT if k == "plan" else TOOL_LIMIT)
                             for k, v in given.items()},
                   "output": None, "error": False}


def _results(entry):
    content = (entry.get("message") or {}).get("content")
    for block in content if isinstance(content, list) else []:
        if block.get("type") == "tool_result":
            yield block


IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")


def _pictures(block):
    """The images inside one tool result, such as screenshots."""
    content = block.get("content")
    sources = [b.get("source") or {} for b in content if isinstance(b, dict) and b.get("type") == "image"] \
        if isinstance(content, list) else []
    return [s for s in sources if s.get("type") == "base64" and s.get("media_type") in IMAGE_TYPES]


def image(home, session_id, call, index):
    """One image a tool call returned, as {type, data} with base64 data."""
    if antigravity.owns(session_id):
        return antigravity.image(home, session_id, call, index)
    if codex.owns(session_id):
        return codex.image(home, session_id, call, index)
    path = _transcript_path(home, session_id)
    if not path or not call or index < 0:
        raise KeyError(call)
    with open(path, "rb") as f:
        for raw in f:
            if call.encode() not in raw or b'"tool_result"' not in raw:
                continue
            try:
                blocks = list(_results(json.loads(raw)))
            except ValueError:
                continue
            for block in blocks:
                found = _pictures(block) if block.get("tool_use_id") == call else []
                if index < len(found):
                    return {"type": found[index]["media_type"], "data": found[index].get("data", "")}
    raise KeyError(call)


def messages(home, session_id, limit=300):
    if antigravity.owns(session_id):
        return antigravity.messages(home, session_id, limit)
    if codex.owns(session_id):
        return codex.messages(home, session_id, limit)
    path = _transcript_path(home, session_id)
    if not path:
        return []
    with open(path, "rb") as f:
        f.seek(max(0, os.path.getsize(path) - TAIL_BYTES))
        lines = f.read().decode("utf-8", "replace").split("\n")
    out, calls = [], {}
    for number, line in enumerate(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # first line cut by the tail, or a line still being written
        for block in _results(entry):
            call = calls.get(block.get("tool_use_id"))
            if call:
                call["output"] = _cut(_result_text(block.get("content")), TOOL_LIMIT)
                call["error"] = bool(block.get("is_error"))
                pictures = len(_pictures(block))
                if pictures:  # fetched one by one, only when the phone shows them
                    call["images"], call["call"] = pictures, block.get("tool_use_id")
        for index, item in enumerate(_parse(entry)):
            if item["role"] == "tool":
                calls[item.pop("callId")] = item
            elif not item["text"].strip():
                continue
            else:
                item["text"] = item["text"][:TEXT_LIMIT]
            item["key"] = "%s.%d" % (entry.get("uuid") or number, index)
            item["at"] = entry.get("timestamp")
            out.append(item)
    return _plans(out)[-limit:]


def suggestion(items):
    """The next-step box or question still waiting at the end of a chat, if any."""
    for item in reversed(items):
        if item["role"] in ("user", "relayed"):
            return None  # already answered
        if item["role"] != "tool":
            continue
        given = item["input"]
        try:
            if item["name"] == "mcp__ccd_turn__wrap_up":
                if not given.get("ask"):
                    return None
                actions = json.loads(given.get("actions") or "[]")
                options = [a.get("label") or (a.get("action") or "").replace("_", " ").capitalize()
                           for a in actions if a.get("action") not in ("archive", "new_session")]
                return {"key": item["key"], "ask": given["ask"], "recap": given.get("recap", ""),
                        "options": [o for o in options if o], "dialog": False}
            if item["name"] == "AskUserQuestion" and item["output"] is None:
                asked = json.loads(given["questions"])
                return {"key": item["key"], "ask": "\n".join(q["question"] for q in asked), "recap": "",
                        "options": [o["label"] for q in asked for o in q["options"]], "dialog": True}
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
    return None


def _plans(items):
    """Fold the task-list calls into one live checklist per turn, kept under the latest step."""
    out, plan = [], None
    for item in items:
        if item["role"] in ("user", "relayed"):
            plan = None
        name = item.get("name") if item["role"] == "tool" and not item["error"] else None
        if name not in ("mcp__ccd_turn__update_plan", "mcp__ccd_turn__wrap_up", "TodoWrite"):
            out.append(item)
            continue
        try:
            given = {k: json.loads(v) if k in ("items", "todos", "done", "start", "advance") else v
                     for k, v in item["input"].items()}
            if name == "mcp__ccd_turn__wrap_up":
                for step in plan["steps"] if plan else []:
                    if step["status"] == "in_progress":
                        step["status"] = "completed"
                out.append(item)  # the next-step box reads this one
                continue
            rows = given.get("items") or given.get("todos")
            if rows:
                steps = [{"text": r["content"], "status": r.get("status", "pending")} for r in rows]
                if plan:
                    out.remove(plan)
                plan = {"role": "plan", "key": plan["key"] if plan else item["key"], "at": item["at"],
                        "intro": given.get("intro", ""), "steps": steps}
            elif plan:
                steps = plan["steps"]
                if given.get("advance"):
                    now = next((i for i, s in enumerate(steps) if s["status"] == "in_progress"), None)
                    if now is not None:
                        steps[now]["status"] = "completed"
                    following = next((s for s in steps if s["status"] == "pending"), None)
                    if following:
                        following["status"] = "in_progress"
                for number in given.get("done", []):
                    if 0 < number <= len(steps):
                        steps[number - 1]["status"] = "completed"
                number = given.get("start", 0)
                if 0 < number <= len(steps):
                    steps[number - 1]["status"] = "in_progress"
                out.remove(plan)
            else:
                continue  # the list began before the part of the transcript we read
            out.append(plan)
        except (ValueError, KeyError, TypeError, AttributeError):
            out.append(item)
    return out


def version(home, session_id):
    """Changes whenever the transcript does."""
    if antigravity.owns(session_id):
        return antigravity.version(home, session_id)
    if codex.owns(session_id):
        return codex.version(home, session_id)
    path = _transcript_path(home, session_id)
    return "%d" % os.path.getsize(path) if path else "0"
