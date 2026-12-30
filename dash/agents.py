"""The agents a session started, read from the files Claude keeps for them. Never writes."""
import glob
import json
import re
import time
from datetime import datetime
from pathlib import Path

from . import antigravity, codex, sessions

ID = re.compile(r"[\w-]{1,80}")
QUIET = 1800  # an unfinished agent that wrote nothing for this long is not running


def _folder(home, session_id):
    path = sessions._transcript_path(home, session_id)
    return Path(path[:-len(".jsonl")]) / "subagents" if path else None


def _metas(home, session_id):
    folder = _folder(home, session_id)
    found = glob.glob(glob.escape(str(folder)) + "/**/agent-*.meta.json", recursive=True) if folder else []
    return {Path(p).name[len("agent-"):-len(".meta.json")]: Path(p) for p in found}


def count(home, session_id):
    if antigravity.owns(session_id):
        return antigravity.agent_count(home, session_id)
    if codex.owns(session_id):
        return codex.agent_count(home, session_id)
    return len(_metas(home, session_id))


def _talk(path):
    """(what was said and done, whether it ended, first and last time) of one agent."""
    items, calls, ended, times = [], {}, False, []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        lines = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("timestamp"):
            times.append(entry["timestamp"])
        for block in sessions._results(entry):
            call = calls.get(block.get("tool_use_id"))
            if call:
                call["error"] = bool(block.get("is_error"))
        kind = entry.get("type")
        message = entry.get("message") or {}
        content = message.get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        origin = (entry.get("origin") or {}).get("kind")
        if kind == "user":
            # the first words are the prompt, later ones from the session are follow-ups
            if origin == "coordinator" or (not items and not entry.get("isMeta")):
                text = "\n".join(b.get("text", "") for b in content or [] if b.get("type") == "text").strip()
                if text:
                    items.append({"role": "prompt", "text": text[:sessions.TEXT_LIMIT]})
                    ended = False
        elif kind == "assistant":
            for block in content or []:
                given = block.get("input") or {}
                if block.get("type") == "text" and block.get("text", "").strip():
                    items.append({"role": "reply", "text": block["text"][:sessions.TEXT_LIMIT]})
                elif block.get("type") == "tool_use" and block.get("name") == "SubagentHandback":
                    items.append({"role": "reply", "text": str(given.get("message", ""))[:sessions.TEXT_LIMIT]})
                    ended = True
                elif block.get("type") == "tool_use":
                    what = next((str(given[k]) for k in ("description", "file_path", "pattern", "query", "url",
                                                        "command") if given.get(k)), "")
                    step = {"role": "tool", "name": block.get("name") or "tool",
                            "what": " ".join(what.split())[:120], "error": False}
                    calls[block.get("id")] = step
                    items.append(step)
            if message.get("stop_reason") == "end_turn":
                ended = True
    return items, ended, (times[0], times[-1]) if times else (None, None)


def _seconds(first, last):
    try:
        a, b = (datetime.fromisoformat(t.replace("Z", "+00:00")) for t in (first, last))
        return int((b - a).total_seconds())
    except (AttributeError, ValueError):
        return 0


def _row(agent_id, meta_path, busy):
    meta = sessions._load(meta_path) or {}
    log = meta_path.with_name(meta_path.name.replace(".meta.json", ".jsonl"))
    items, ended, (first, last) = _talk(log)
    try:
        age = time.time() - log.stat().st_mtime
    except OSError:
        age = QUIET
    done = bool(meta.get("finished")) or ended
    status = "done" if done else "running" if busy and age < QUIET else "stopped"
    return {"id": agent_id, "title": meta.get("description") or "Agent", "type": meta.get("agentType") or "",
            "model": meta.get("model") or "", "status": status, "startedAt": first,
            "seconds": _seconds(first, last), "tools": sum(i["role"] == "tool" for i in items)}, items


def for_session(home, session_id, busy):
    """Newest first, without what was said."""
    if antigravity.owns(session_id):
        return antigravity.agents(home, session_id)
    if codex.owns(session_id):
        return codex.agents(home, session_id)
    rows = [_row(agent_id, path, busy)[0] for agent_id, path in _metas(home, session_id).items()]
    return sorted(rows, key=lambda r: r["startedAt"] or "", reverse=True)


def detail(home, session_id, agent_id, busy):
    if antigravity.owns(session_id):
        return antigravity.agent(home, session_id, agent_id)
    if codex.owns(session_id):
        return codex.agent(home, session_id, agent_id)
    path = _metas(home, session_id).get(agent_id) if ID.fullmatch(agent_id or "") else None
    if not path:
        raise KeyError(agent_id)
    row, items = _row(agent_id, path, busy)
    return dict(row, items=items[-300:])
