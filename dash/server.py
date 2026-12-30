"""Phone page and JSON API. Run: python3 -m dash.server"""
import gzip
import hmac
import json
import os
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from dash import agents, antigravity, codex, later, link, loops, loose, newchat, pulls, push, relay, rewind, sessions, system, uploads, usage

PORT = 8787
MAX_MESSAGE = 8000
MAX_UPLOAD_BODY = uploads.MAX_BYTES * 4 // 3 + MAX_MESSAGE * 8  # files arrive as base64
UPLOADS = Path.home() / ".claude-dash/uploads"
CONFIG = Path.home() / ".claude-dash/config.json"
PAGE = Path(__file__).parent / "static/index.html"
WORKER = Path(__file__).parent / "static/sw.js"
PIDFILE = Path.home() / ".claude-dash/server.pid"


def load_config():
    if not CONFIG.exists():
        CONFIG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        CONFIG.touch(mode=0o600)
        name = socket.gethostname().split(".")[0]
        CONFIG.write_text(json.dumps(
            {"name": name, "token": secrets.token_urlsafe(24), "peers": []}, indent=2), encoding="utf-8")
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def save_config(config):
    CONFIG.write_text(json.dumps(config, indent=2), encoding="utf-8")


def port_of(config):
    return int(config.get("port") or PORT)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = not system.WINDOWS  # on Windows this would let two servers share a port


class Handler(BaseHTTPRequestHandler):
    config = {}

    def log_message(self, *args):
        pass

    def reply(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        # chat history is large and compresses to a fraction, which matters on a phone network
        small = len(data) < 1024 or "gzip" not in self.headers.get("Accept-Encoding", "")
        if not small:
            data = gzip.compress(data, 5)
        self.send_response(code)
        self.send_header("Content-Type", kind)
        if not small:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        given = self.headers.get("Authorization", "").encode()
        return hmac.compare_digest(given, ("Bearer " + self.config["token"]).encode())

    def peer(self, name):
        return next((p for p in self.config.get("peers", []) if p["name"] == name), None)

    def forward(self, peer, path, body=None, timeout=10):
        request = urllib.request.Request(
            peer["url"].rstrip("/") + path, data=body,
            headers={"Authorization": "Bearer " + peer["token"], "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)

    def all_sessions(self, local_only):
        me = self.config["name"]
        rows = [dict(r, machine=me) for r in sessions.list_sessions()]
        offline = []
        for peer in [] if local_only else self.config.get("peers", []):
            try:
                theirs = self.forward(peer, "/api/sessions?local=1", timeout=4)["sessions"]
                rows += [dict(r, machine=peer["name"]) for r in theirs]
            except (OSError, ValueError, KeyError):
                offline.append(peer["name"])
        rows.sort(key=lambda r: r["lastActivityAt"], reverse=True)
        return {"sessions": rows, "offline": offline}

    def look(self, row):
        """For notifications: the box a session is waiting on, and its last reply."""
        if row["machine"] == self.config["name"]:
            found = sessions.messages(Path.home(), row["id"])
            box = sessions.suggestion(found)
        else:
            peer = self.peer(row["machine"])
            theirs = self.forward(peer, "/api/messages?" + urllib.parse.urlencode({"id": row["id"]}))
            found, box = theirs.get("messages", []), theirs.get("suggestion")
        said = next((m["text"] for m in reversed(found) if m["role"] == "assistant"), "")
        return box, said

    def loose_ends(self, local_only):
        gone = set(loose.dropped())
        rows = [dict(r, machine=self.config["name"]) for r in loose.collect()]
        offline = []
        for peer in [] if local_only else self.config.get("peers", []):
            try:
                theirs = self.forward(peer, "/api/loose?local=1", timeout=10)["items"]
                rows += [dict(r, machine=peer["name"]) for r in theirs]
            except (OSError, ValueError, KeyError):  # offline, or an older copy without this
                offline.append(peer["name"])
        rows = sorted((r for r in rows if r["key"] not in gone), key=lambda r: r["at"])
        return {"items": rows, "offline": offline}

    def undo_point(self, session_id, text):
        """Save the project before delivering. A message still goes if this cannot be done."""
        try:
            busy = any(r["id"] == session_id and r["status"] == "busy" for r in sessions.list_sessions())
            return rewind.save(session_id, sessions.folder_of(Path.home(), session_id), text, busy), ""
        except rewind.RewindError as error:
            return None, str(error)
        except (OSError, KeyError):
            return None, "Could not save the project, so this message cannot be undone."

    def message_of(self, data):
        """The text to deliver, with any attached files saved and listed under it."""
        text = str(data.get("text", "")).strip()
        files = data.get("files") or []
        if not (text or files) or len(text) > MAX_MESSAGE:
            raise later.LaterError("Message must be 1-%d characters" % MAX_MESSAGE)
        if files:
            paths = uploads.save(files, UPLOADS)
            text = "%s\n\nAttached files (saved on this computer by Claude Dash):\n%s" % (
                text or "See the attached files.", "\n".join(map(str, paths)))
        return text

    def deliver(self, session_id, text):
        """Save an undo point, then send. Returns why there is no undo point, if so."""
        point, why = self.undo_point(session_id, text)
        try:
            relay.send(relay.target(sessions.list_sessions(), session_id), text)
        except relay.RelayError as error:
            # after a time-out it may still have arrived, so keep the undo point then
            if point and not error.delivered and "Timed out" not in str(error):
                rewind.discard(point)
            raise
        return why

    def reset_times(self, session_id):
        return usage.report(Path.home(), session_id)["windows"]

    def chat(self, session_id):
        """(messages, whether it is waiting on a question), for loops."""
        found = sessions.messages(Path.home(), session_id)
        box = sessions.suggestion(found)
        return found, bool(box and box["dialog"])

    def limit_full(self, session_id):
        return any((w.get("percent") or 0) >= 100 for w in self.reset_times(session_id))

    def loop_send(self, loop, text):
        if loop["first"]:  # one undo point, from before the whole loop
            self.deliver(loop["session"], text)
        else:
            relay.send(relay.target(sessions.list_sessions(), loop["session"]), text)

    def schedule(self, data):
        sid = str(data.get("id", ""))
        row = next((r for r in sessions.list_sessions() if r["id"] == sid), None)
        if not row:
            raise KeyError(sid)
        at, reset = data.get("at"), data.get("at") is None
        if reset:
            label, when = later.next_reset(self.reset_times(sid))
            if not when:
                raise later.LaterError("The reset time is not known right now. Pick a time instead.")
            at = when + later.GRACE
        at = float(at)
        return later.add(sid, row["title"], self.message_of(data), at, reset)

    def rewind(self, data):
        sid, point = str(data.get("id", "")), str(data.get("point", ""))
        rows = sessions.list_sessions()
        row = next((r for r in rows if r["id"] == sid), None)
        if not row:
            raise KeyError(sid)
        dry = not data.get("apply")
        if not dry and row["status"] == "busy":
            raise rewind.RewindError("The session is still working. Wait until it stops.")
        result = rewind.apply(sid, point, redo=bool(data.get("redo")), dry=dry)
        folder = sessions.folder_of(Path.home(), sid)
        result["busy"] = row["status"] == "busy"
        result["others"] = [r["title"] for r in rows if r["id"] != sid and r["status"] != "stopped"
                            and sessions.folder_of(Path.home(), r["id"]) == folder]
        return result

    def handle_api(self, body=None):
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        if not self.authorized():
            return self.reply(401, {"error": "Wrong token"})
        if link.is_phone(self.client_address[0], self.server.server_address[0],
                         self.headers.get("User-Agent", "")):
            try:
                link.SEEN.touch(mode=0o600)
            except OSError:
                pass
        try:
            if url.path == "/api/sessions" and body is None:
                return self.reply(200, self.all_sessions(query.get("local") == "1"))
            data = json.loads(body) if body else query
            if url.path == "/api/push":  # this Mac sends the notifications, for both
                if body is None:
                    return self.reply(200, {"key": push.public_key()})
                if not push.public_key():
                    return self.reply(409, {"error": "Notifications are not installed on this computer"})
                phone = push.subscribe(data.get("subscription"))
                if data.get("hello"):
                    push.send({"title": "Claude Dash", "body": "Notifications are on."}, only=phone)
                return self.reply(200, {"ok": True})
            if url.path == "/api/loose" and body is None:  # covers both Macs
                return self.reply(200, self.loose_ends(query.get("local") == "1"))
            if url.path == "/api/loose/drop" and body is not None:
                loose.drop(data.get("key", ""))
                return self.reply(200, {"ok": True})
            machine = data.get("machine") or self.config["name"]
            if machine != self.config["name"]:
                peer = self.peer(machine)
                if not peer:
                    return self.reply(404, {"error": "Unknown machine"})
                forwarded = None
                if body is not None:
                    forwarded = json.dumps(dict(data, machine=None)).encode()
                    path = url.path
                else:
                    path = url.path + "?" + urllib.parse.urlencode({k: v for k, v in data.items() if k != "machine"})
                return self.reply(200, self.forward(peer, path, forwarded, timeout=130))
            if url.path == "/api/messages" and body is None:
                sid = data.get("id", "")
                current = "%s|%s|%s|%s" % (sessions.version(Path.home(), sid), rewind.state(sid), later.state(sid),
                                         loops.state(sid))
                if data.get("v") == current:
                    return self.reply(200, {"version": current})
                found = rewind.hide(sid, sessions.messages(Path.home(), sid))
                return self.reply(200, {"version": current, "messages": found,
                                        "suggestion": sessions.suggestion(found),
                                        "rewind": rewind.for_session(sid), "later": later.for_session(sid),
                                        "loops": loops.for_session(sid),
                                        "agents": agents.count(Path.home(), sid)})
            if url.path in ("/api/agents", "/api/agent") and body is None:
                sid = data.get("id", "")
                busy = any(r["id"] == sid and r["status"] == "busy" for r in sessions.list_sessions())
                if url.path == "/api/agents":
                    return self.reply(200, {"agents": agents.for_session(Path.home(), sid, busy)})
                return self.reply(200, agents.detail(Path.home(), sid, data.get("agent", ""), busy))
            if url.path == "/api/image" and body is None:
                return self.reply(200, sessions.image(Path.home(), data.get("id", ""), data.get("call", ""),
                                                      int(data.get("n", 0))))
            if url.path == "/api/usage" and body is None:
                return self.reply(200, usage.report(Path.home(), data.get("id", "")))
            if url.path == "/api/send" and body is not None:
                sid = data.get("id")
                relay.target(sessions.list_sessions(), sid)  # before saving anything
                try:
                    return self.reply(200, {"ok": True, "noUndo": self.deliver(sid, self.message_of(data))})
                except relay.RelayError as error:
                    if not error.delivered:
                        raise
                    return self.reply(200, {"ok": True, "warning": str(error)})
            if url.path == "/api/later" and body is None:
                label, when = later.next_reset(self.reset_times(data.get("id", "")))
                return self.reply(200, {"label": label, "reset": when and int(when * 1000)})
            if url.path == "/api/later":
                self.schedule(data)
                return self.reply(200, {"ok": True})
            if url.path == "/api/later/cancel" and body is not None:
                later.cancel(str(data.get("item", "")))
                return self.reply(200, {"ok": True})
            if url.path == "/api/pr" and body is None:
                # only a pull request that the named session lists, never any address
                row = next((r for r in sessions.list_sessions() if r["id"] == data.get("id")), None)
                if not row or data.get("url") not in [p["url"] for p in row["prs"]]:
                    return self.reply(404, {"error": "That pull request is not in this session"})
                return self.reply(200, pulls.fetch(data["url"]))
            if url.path == "/api/pr-titles" and body is None:
                row = next((r for r in sessions.list_sessions() if r["id"] == data.get("id")), None)
                return self.reply(200, {"titles": pulls.titles([p["url"] for p in row["prs"]] if row else [])})
            if url.path == "/api/loop" and body is not None:
                sid = str(data.get("id", ""))
                relay.target(sessions.list_sessions(), sid)
                row = next(r for r in sessions.list_sessions() if r["id"] == sid)
                at = 0
                if data.get("atReset"):
                    when = later.next_reset(self.reset_times(sid))[1]
                    if not when:
                        raise loops.LoopError("The reset time is not known right now. Untick the box to start now.")
                    at = when + later.GRACE
                loops.start(sid, row["title"], data.get("goal"), data.get("check"), data.get("rounds"), at)
                return self.reply(200, {"ok": True})
            if url.path == "/api/loop/stop" and body is not None:
                loops.stop(str(data.get("item", "")))
                return self.reply(200, {"ok": True})
            if url.path == "/api/folders" and body is None:
                return self.reply(200, newchat.folders(data.get("path", ""), app=data.get("app", "")))
            if url.path == "/api/folders":
                return self.reply(200, newchat.make_folder(str(data.get("parent", "")), str(data.get("name", "")),
                                                           app=data.get("app", "")))
            if url.path == "/api/new" and body is not None:
                if data.get("app") == "antigravity":
                    sid, folder = newchat.start_antigravity(str(data.get("text", "")), str(data.get("folder", "")))
                    return self.reply(200, {"folder": folder, "id": sid})
                if data.get("app") == "codex":
                    sid, folder = newchat.start_codex(str(data.get("text", "")), str(data.get("folder", "")))
                    return self.reply(200, {"folder": folder, "id": sid})
                folder = newchat.open_chat(str(data.get("text", "")), str(data.get("folder", "")))
                return self.reply(200, {"folder": folder})
            if url.path == "/api/rewind" and body is not None:
                return self.reply(200, self.rewind(data))
            if url.path == "/api/suggest" and body is not None:
                sid = str(data.get("id", ""))
                found = rewind.hide(sid, sessions.messages(Path.home(), sid))
                return self.reply(200, {"text": relay.suggest(found, sid)})
            return self.reply(404, {"error": "Not found"})
        except KeyError:
            return self.reply(404, {"error": "Unknown session"})
        except (relay.RelayError, rewind.RewindError, newchat.NewChatError, later.LaterError,
                pulls.PullError, loops.LoopError) as error:
            return self.reply(409, {"error": str(error)})
        except urllib.error.HTTPError as error:
            return self.reply(error.code, error.read())
        except OSError:
            return self.reply(502, {"error": "Could not reach that machine"})
        except (ValueError, AttributeError):
            return self.reply(400, {"error": "Bad request"})

    def do_GET(self):
        if self.path == "/":
            return self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        if self.path == "/sw.js":
            return self.reply(200, WORKER.read_bytes(), "text/javascript; charset=utf-8")
        if self.path.startswith("/?"):  # opened from a notification
            return self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        self.handle_api()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not self.authorized():  # before reading a body that may be large
            return self.reply(401, {"error": "Wrong token"})
        if length > (MAX_UPLOAD_BODY if self.path in ("/api/send", "/api/later") else MAX_MESSAGE * 8):
            return self.reply(413, {"error": "Too large"})
        self.handle_api(self.rfile.read(length))


def follow_tailscale(port, wait=5):
    """Listen on the Tailscale address whenever there is one. It can appear after the server
    starts (at login), or change when Tailscale is signed in to another account."""
    server, current, complained = None, None, None
    while True:
        ip = system.tailscale_ip()
        if ip and ip != current:
            try:
                fresh = Server((ip, port), Handler)
            except OSError as error:
                if complained != ip:
                    complained = ip
                    print("Cannot listen on %s:%d yet (%s)" % (ip, port, error.strerror), flush=True)
            else:
                if server:
                    server.shutdown()
                    server.server_close()
                server, current = fresh, ip
                threading.Thread(target=server.serve_forever, daemon=True).start()
                print("http://%s:%d" % (ip, port), flush=True)
        time.sleep(30 if current else wait)


def main():
    Handler.config = load_config()
    antigravity.config = codex.config = Handler.config
    port = port_of(Handler.config)
    try:
        local = Server(("127.0.0.1", port), Handler)
    except OSError:
        sys.exit("Port %d is in use. Is Claude Dash already running? Try `claude-dash status`." % port)
    me = Handler.__new__(Handler)  # only its session helpers are used, not a request

    def tell(item, sent):
        if push.webpush and push.load():
            push.send({"title": "%s: scheduled message %s" % (item["title"][:50], "sent" if sent else "not sent"),
                       "body": item["text"][:80], "id": item["session"], "machine": me.config["name"]})

    threading.Thread(target=later.watch, daemon=True,
                     args=(sessions.list_sessions, me.reset_times,
                           lambda item: me.deliver(item["session"], item["text"]), tell)).start()
    def ended(loop):
        if push.webpush and push.load():
            push.send({"title": "%s: loop finished" % loop["title"][:50], "body": loop["note"][:90],
                       "id": loop["session"], "machine": me.config["name"]})

    threading.Thread(target=loops.watch, daemon=True,
                     args=(sessions.list_sessions, me.chat, me.limit_full, me.loop_send, ended)).start()
    if push.webpush:
        threading.Thread(target=push.watch, daemon=True,
                         args=(lambda: me.all_sessions(False)["sessions"], me.look,
                               lambda: len(me.loose_ends(False)["items"]))).start()
    print("http://127.0.0.1:%d" % port, flush=True)
    if not system.tailscale_ip():
        print("Waiting for Tailscale: reachable from this computer only for now.", flush=True)
    print("Token is in %s" % CONFIG, flush=True)
    threading.Thread(target=follow_tailscale, daemon=True, args=(port,)).start()
    PIDFILE.write_text(str(os.getpid()))
    if Handler.config.get("keep_awake", True):
        system.keep_awake()
    try:
        local.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    finally:
        PIDFILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
