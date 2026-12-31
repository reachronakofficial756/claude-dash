import threading
import sqlite3
import base64
import datetime
import json
import os
import plistlib
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from dash import antigravity, codex, link, service, cli, system, agents, loops, pulls, later, newchat, rewind, loose, push, uploads, relay, server, sessions, usage


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


class SessionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        base = self.home / "Library/Application Support/Claude/claude-code-sessions/a/b"
        write(base / "local_1.json", {
            "sessionId": "local_1", "cliSessionId": "c1", "title": "Fix login",
            "cwd": "/x/proj", "lastActivityAt": 20,
            "prs": [{"prNumber": 7, "repo": "o/r", "url": "https://h/7", "state": "OPEN"}],
        })
        write(base / "local_2.json", {"sessionId": "local_2", "title": "Old", "isArchived": True})
        write(self.home / ".claude/sessions/1.json", {
            "hostSessionId": "local_1", "pid": os.getpid(), "status": "busy", "name": "fix-login",
        })

    def transcript(self, *entries):
        lines = "\n".join(json.dumps(e) for e in entries)
        write(self.home / ".claude/projects/p/c1.jsonl", lines + "\n{half a line")

    def test_list_joins_registry_and_skips_archived(self):
        [s] = sessions.list_sessions(self.home)
        self.assertEqual((s["id"], s["status"], s["name"], s["folder"]), ("local_1", "busy", "fix-login", "proj"))
        self.assertEqual(s["prs"][0]["number"], 7)

    def test_every_desktop_profile_is_listed_and_labelled(self):
        other = self.home / "Library/Application Support/Claude-Work/claude-code-sessions/a/b"
        write(other / "local_3.json", {"sessionId": "local_3", "title": "Other", "lastActivityAt": 30})
        got = [(s["id"], s["profile"]) for s in sessions.list_sessions(self.home)]
        self.assertEqual(got, [("local_3", "Work"), ("local_1", "Main")])
        self.assertEqual(sessions.messages(self.home, "local_3"), [])

    def test_twin_app_profiles_are_listed_and_named_by_account(self):
        data = self.home / "Library/Application Support/claude-desktop-twins/profiles/p"
        write(data / "claude-code-sessions/a/org-t/local_9.json", {"sessionId": "local_9"})
        record = self.home / "Library/Application Support/claude-desktop-twins/accounts/p.plist"
        record.parent.mkdir(parents=True)
        record.write_bytes(plistlib.dumps({"Label": "pat@example.com", "DataDir": str(data)}))
        rows = {r["id"]: r["profile"] for r in sessions.list_sessions(self.home)}
        self.assertEqual(rows["local_9"], "pat")
        self.assertEqual(sessions.account_of(self.home, "local_9"), ("org-t", "pat"))

    def test_dead_process_is_not_running(self):
        write(self.home / ".claude/sessions/1.json",
              {"hostSessionId": "local_1", "pid": 999999999, "status": "busy", "name": "n"})
        [s] = sessions.list_sessions(self.home)
        self.assertEqual(s["status"], "stopped")

    def test_messages_show_user_peer_and_assistant_text(self):
        self.transcript(
            {"type": "user", "message": {"content": "hello"}},
            {"type": "user", "origin": {"kind": "human"}, "message": {"content": "typed"}},
            {"type": "user", "origin": {"kind": "task-notification"}, "message": {"content": "noise"}},
            {"type": "user", "isMeta": True, "message": {"content": "hidden"}},
            {"type": "user", "isMeta": True, "origin": {"kind": "peer", "body": "from phone"},
             "message": {"content": "wrapper"}},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": "hi"}, {"type": "tool_use", "name": "Bash"}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "out"}]}},
        )
        got = [(m["role"], m.get("text") or m.get("name")) for m in sessions.messages(self.home, "local_1")]
        self.assertEqual(got, [("user", "hello"), ("user", "typed"), ("relayed", "from phone"),
                               ("assistant", "hi"), ("tool", "Bash")])

    def test_thinking_and_tool_input_output_are_kept(self):
        self.transcript(
            {"type": "assistant", "uuid": "u1", "message": {"content": [
                {"type": "thinking", "thinking": ""}, {"type": "thinking", "thinking": "hmm"},
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                 "content": [{"type": "text", "text": "boom"}, {"type": "image"}]}]}},
        )
        think, tool = sessions.messages(self.home, "local_1")
        self.assertEqual((think["role"], think["text"]), ("thinking", "hmm"))
        self.assertEqual((tool["input"], tool["output"], tool["error"]),
                         ({"command": "ls"}, "boom\n[image]", True))
        self.assertNotEqual(think["key"], tool["key"])

    def test_long_tool_data_is_cut(self):
        self.transcript({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t", "name": "Write", "input": {"content": "x" * 50000}}]}})
        [tool] = sessions.messages(self.home, "local_1")
        self.assertLess(len(tool["input"]["content"]), 5000)
        self.assertIsNone(tool["output"])

    def test_next_step_box_is_offered_until_answered(self):
        box = {"type": "assistant", "uuid": "u9", "message": {"content": [
            {"type": "tool_use", "id": "w", "name": "mcp__ccd_turn__wrap_up", "input": {
                "ask": "Post it?", "recap": "Done.",
                "actions": [{"label": "Post it"}, {"action": "create_pr"}, {"action": "archive"}]}}]}}
        self.transcript(box)
        got = sessions.suggestion(sessions.messages(self.home, "local_1"))
        self.assertEqual((got["ask"], got["options"], got["dialog"]), ("Post it?", ["Post it", "Create pr"], False))
        self.transcript(box, {"type": "user", "message": {"content": "no"}})
        self.assertIsNone(sessions.suggestion(sessions.messages(self.home, "local_1")))

    def test_open_question_dialog_is_read_only(self):
        self.transcript({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "q", "name": "AskUserQuestion", "input": {
                "questions": [{"question": "Which?", "options": [{"label": "A"}, {"label": "B"}]}]}}]}})
        got = sessions.suggestion(sessions.messages(self.home, "local_1"))
        self.assertEqual((got["ask"], got["options"], got["dialog"]), ("Which?", ["A", "B"], True))

    def test_plan_calls_become_one_live_checklist(self):
        def call(i, name, given):
            return {"type": "assistant", "uuid": "u%d" % i, "message": {"content": [
                {"type": "tool_use", "id": "t%d" % i, "name": name, "input": given}]}}
        steps = [{"content": c, "status": "in_progress" if c == "a" else "pending"} for c in "abcd"]
        plan = "mcp__ccd_turn__update_plan"
        self.transcript(
            call(1, plan, {"intro": "Going.", "items": steps}), call(2, "Bash", {"command": "ls"}),
            call(3, plan, {"advance": True}), call(4, plan, {"done": [2], "start": 4}),
            call(5, "mcp__ccd_turn__wrap_up", {"recap": "r"}))
        got = sessions.messages(self.home, "local_1")
        self.assertEqual([m.get("name", m["role"]) for m in got], ["Bash", "plan", "mcp__ccd_turn__wrap_up"])
        self.assertEqual(got[1]["intro"], "Going.")
        self.assertEqual([s["status"] for s in got[1]["steps"]],
                         ["completed", "completed", "pending", "completed"])

    def test_unknown_session_raises(self):
        with self.assertRaises(KeyError):
            sessions.messages(self.home, "../../etc")


def stream(message, ok=True):
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t", "name": "SendMessage", "input": {"message": message}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t",
             "content": [{"type": "text", "text": json.dumps({"success": ok, "message": "m"})}]}]}},
    ]
    return "\n".join(json.dumps(e) for e in events)


class RelayTest(unittest.TestCase):
    def test_exact_delivery_is_accepted(self):
        relay.check(stream("do it"), "do it")

    def test_failed_or_altered_or_missing_send_raises(self):
        for out in (stream("do it", ok=False), stream("Do it!"), ""):
            with self.assertRaises(relay.RelayError):
                relay.check(out, "do it")

    def test_suggestion_uses_haiku_and_only_a_short_tail(self):
        items = [{"role": "assistant", "text": "old%d " % n + "x" * 5000} for n in range(20)]
        items.append({"role": "tool", "name": "Bash"})
        reply = mock.Mock(returncode=0, stdout="Run the tests\n")
        with mock.patch.object(relay, "find_claude", return_value="claude"), \
                mock.patch.object(relay.subprocess, "run", return_value=reply) as run:
            self.assertEqual(relay.suggest(items), "Run the tests")
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("--model") + 1], "haiku")
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertLess(len(run.call_args.kwargs["input"]), 5000)
        with self.assertRaises(relay.RelayError):
            relay.suggest([])

    def test_send_retries_only_when_nothing_was_sent(self):
        quiet = mock.Mock(stdout=json.dumps({"type": "result", "result": "I will not"}), stderr="")
        good = mock.Mock(stdout=stream("hi"), stderr="")
        with mock.patch.object(relay, "_deliver", side_effect=[quiet, good]) as run:
            relay.send("n", "hi")
        self.assertEqual(run.call_count, 2)
        self.assertIn("--strict-mcp-config", run.call_args.args[0])
        with mock.patch.object(relay, "_deliver", side_effect=[quiet, quiet]):
            with self.assertRaisesRegex(relay.RelayError, "Relay said: I will not"):
                relay.send("n", "hi")
        with mock.patch.object(relay, "_deliver", return_value=mock.Mock(stdout=stream("hi", ok=False), stderr="")) as run:
            with self.assertRaises(relay.RelayError):
                relay.send("n", "hi")
        self.assertEqual(run.call_count, 1)

    @unittest.skipIf(system.WINDOWS, "uses a shell script")
    def test_delivery_returns_as_soon_as_the_send_is_answered(self):
        lines = stream("hi").replace('": ', '":').split("\n")
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "claude"
            write(fake, "#!/bin/sh\ncat >/dev/null\n" + "".join("echo '%s'\n" % l for l in lines) + "sleep 5\n")
            fake.chmod(0o700)
            with mock.patch.object(relay, "find_claude", return_value=str(fake)):
                started = time.time()
                relay.send("n", "hi")
            self.assertLess(time.time() - started, 4)

    def test_target_needs_running_session_with_unique_name(self):
        a = {"id": "1", "name": "n", "status": "idle"}
        self.assertEqual(relay.target([a], "1"), "n")
        for rows in ([dict(a, status="stopped")], [a, dict(a, id="2")], []):
            with self.assertRaises(relay.RelayError):
                relay.target(rows, "1")

    @unittest.skipIf(system.WINDOWS, "the program has another name on Windows")
    def test_claude_binary_is_found_at_either_depth(self):
        for folder in ("claude-code-x/a", "claude-code/2.0/hash"):
            with tempfile.TemporaryDirectory() as tmp:
                binary = Path(tmp) / "Library/Application Support/Claude" / folder / "claude.app/Contents/MacOS/claude"
                write(binary, "")
                self.assertEqual(system.find_claude(Path(tmp)), str(binary))


class UsageTest(unittest.TestCase):
    REPORT = ("You are currently using your subscription\n\n"
              "Current session: 11% used · resets Dec 29, 2pm (Asia/Calcutta)\n"
              "Current week (all models): 10% used · resets Jan 4, 9:30am (Asia/Calcutta)\n"
              "Current week (Sonnet only): 3% used\n\n  94%  Start fresh when you switch tasks\n")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        base = self.home / "Library/Application Support"
        write(base / "Claude/claude-code-sessions/acct/org-a/local_1.json", {"sessionId": "local_1"})
        write(base / "Claude-Work/claude-code-sessions/acct/org-b/local_2.json", {"sessionId": "local_2"})
        now = int(time.time() * 1000)
        write(base / "Claude-Work/plan-usage-history.json", {"samples": [
            {"t": now - 6 * 3600 * 1000, "org": "org-b", "u": {"fh": 50, "sd": 20}}]})
        usage._live.clear()

    def test_report_text_is_parsed(self):
        self.assertEqual([(w["label"], w["percent"], w["resets"]) for w in usage.parse(self.REPORT)],
                         [("5-hour limit", 11, "Dec 29, 2pm"), ("Weekly · all models", 10, "Jan 4, 9:30am"),
                          ("Weekly · Sonnet only", 3, "")])

    def test_each_account_gets_only_its_own_limits(self):
        replies = [mock.Mock(stdout=self.REPORT),
                   mock.Mock(stdout='{"loggedIn": true, "orgId": "org-a", "email": "me@x.test"}')]
        with mock.patch.object(relay, "run_claude", side_effect=replies) as run:
            mine = usage.report(self.home, "local_1")
            other = usage.report(self.home, "local_2")
        brief = lambda rep: [(w["percent"], w["resets"]) for w in rep["windows"][:2]]
        self.assertEqual(brief(mine), [(11, "Dec 29, 2pm"), (10, "Jan 4, 9:30am")])
        self.assertEqual((mine["account"], mine["profile"]), ("me@x.test", "Main"))
        # the old 5-hour figure is unknown, not repeated; the weekly one is still meaningful
        self.assertEqual(brief(other), [(None, ""), (20, "")])
        self.assertEqual((other["account"], other["profile"]), ("", "Work"))
        self.assertEqual(run.call_count, 2)  # cached on the second report

    def test_an_extra_login_gives_its_account_live_figures(self):
        extra = self.home / ".claude-dash/logins/work"
        extra.mkdir(parents=True)

        def run(args, prompt, timeout, config_dir=None):
            org = "org-b" if config_dir == str(extra) else "org-a"
            if args[0] == "auth":
                return mock.Mock(stdout=json.dumps({"loggedIn": True, "orgId": org, "email": org + "@x.test"}))
            return mock.Mock(stdout=self.REPORT)

        with mock.patch.object(relay, "run_claude", side_effect=run):
            rep = usage.report(self.home, "local_2")
        self.assertEqual(rep["account"], "org-b@x.test")
        self.assertEqual(rep["windows"][0]["percent"], 11)

    def test_both_limits_are_listed_even_with_no_reading(self):
        with mock.patch.object(relay, "run_claude", return_value=mock.Mock(stdout="rate limited")):
            rep = usage.report(self.home, "local_1")
        self.assertEqual([(w["label"], w["percent"]) for w in rep["windows"]],
                         [("5-hour limit", None), ("Weekly · all models", None)])


class SystemTest(unittest.TestCase):
    def test_tools_are_found_outside_path(self):
        app = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
        with mock.patch.object(system.shutil, "which", return_value=None), \
                mock.patch.object(system.os.path, "isfile", side_effect=lambda p: p == app):
            self.assertEqual(system.find_tool("tailscale"), app)

    def test_tailscale_error_text_is_not_taken_for_an_address(self):
        for text, want in (("100.1.2.3\n", "100.1.2.3"), ("The Tailscale GUI failed to start\n", None)):
            with mock.patch.object(system, "tailscale", return_value=mock.Mock(returncode=0, stdout=text)):
                self.assertEqual(system.tailscale_ip(), want)

    def test_alive(self):
        self.assertTrue(system.alive(os.getpid()))
        for pid in (999999999, 0, None, "x"):
            self.assertFalse(system.alive(pid))

    def test_windows_profiles_are_read_and_mirrors_listed_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for root, at in (("AppData/Roaming", 1), ("AppData/Local/Packages/Claude_x/LocalCache/Roaming", 2)):
                write(home / root / "Claude/claude-code-sessions/a/b/local_1.json",
                      {"sessionId": "local_1", "title": "t%d" % at, "lastActivityAt": at})
            self.assertEqual([r["title"] for r in sessions.list_sessions(home)], ["t2"])


class CliTest(unittest.TestCase):
    def test_every_command_parses(self):
        parser = cli.build_parser()
        extra = {"notifications": ["on"], "peer": ["list"]}
        for name, run, _ in cli.COMMANDS:
            self.assertIs(parser.parse_args([name] + extra.get(name, [])).run, run)

    def run_phone(self, found, running=True, terminal=True):
        config = {"token": "abc", "port": 9000}
        with mock.patch.object(link, "check", return_value=found), \
                mock.patch.object(service, "probe", return_value=1 if running else None), \
                mock.patch.object(service, "reachable", return_value=True), \
                mock.patch.object(cli.sys.stdout, "isatty", return_value=terminal), \
                mock.patch("builtins.print") as printed:
            shown = cli.show_phone(config)
        return shown, str(printed.call_args_list)

    def test_phone_link_carries_the_token_after_the_hash(self):
        shown, text = self.run_phone(link.Link("ok", "100.1.2.3", phones=[("p", True)]))
        self.assertTrue(shown)
        self.assertIn("http://100.1.2.3:9000/#token=abc", text)

    def test_the_private_link_stays_out_of_captured_output(self):
        for found in (link.Link("ok", "100.1.2.3", phones=[("p", True)]), link.Link("off")):
            shown, text = self.run_phone(found, terminal=False)
            self.assertFalse(shown)
            self.assertNotIn("token=", text)

    def test_no_qr_code_that_cannot_work(self):
        for state, (what, _) in link.PROBLEMS.items():
            shown, text = self.run_phone(link.Link(state))
            self.assertFalse(shown)
            self.assertIn(what, text)
        shown, text = self.run_phone(link.Link("ok", "100.1.2.3"), running=False)
        self.assertFalse(shown)
        self.assertIn("not running", text)

    @unittest.skipIf(system.WINDOWS, "Windows has no /dev/tty")
    def test_login_gets_the_terminals_real_device(self):
        with tempfile.NamedTemporaryFile() as device, \
                mock.patch.object(cli.os, "ttyname", return_value=device.name), \
                mock.patch.object(cli.sys, "stdout") as out, \
                mock.patch.object(cli.subprocess, "run") as run:
            out.fileno.return_value = 1
            cli.log_in("claude")
        self.assertEqual(run.call_args.kwargs["stdin"].name, device.name)

    def test_a_broken_settings_file_is_explained(self):
        with mock.patch.object(cli, "need_config", side_effect=json.JSONDecodeError("x", "", 0)), \
                mock.patch("builtins.print") as printed, self.assertRaises(SystemExit):
            cli.main(["status"])
        self.assertIn("not valid JSON", str(printed.call_args_list))


class LinkTest(unittest.TestCase):
    def test_tailscale_states(self):
        for backend, want in (("NeedsLogin", "logged_out"), ("Stopped", "off"), ("NeedsMachineAuth", "approval"),
                              ("Running", "starting"), ("??", "unanswered")):
            self.assertEqual(link.read({"BackendState": backend}).state, want)
        found = link.read({"BackendState": "Running", "Self": {"TailscaleIPs": ["fd::1", "100.1.2.3"]},
                           "Peer": {"a": {"OS": "iOS", "HostName": "ph", "Online": False},
                                    "b": {"OS": "linux", "Online": True}}})
        self.assertEqual((found.state, found.ip, found.phones), ("ok", "100.1.2.3", [("ph", False)]))
        self.assertIn("switched off on your phone (ph)", link.phone_tips(found)[0])
        self.assertIn("No phone", link.phone_tips(link.Link("ok"))[0])

    def test_missing_and_silent_tailscale(self):
        with mock.patch.object(system, "find_tool", return_value=None):
            self.assertEqual(link.check().state, "missing")
        with mock.patch.object(system, "find_tool", return_value="t"), \
                mock.patch.object(system, "tailscale", return_value=None):
            self.assertEqual(link.check().state, "unanswered")

    def test_only_another_device_counts_as_the_phone(self):
        self.assertTrue(link.is_phone("100.9.9.9", "100.1.1.1", "Mozilla/5.0"))
        for client, agent in (("127.0.0.1", "x"), ("100.1.1.1", "x"), ("100.9.9.9", "Python-urllib/3.13")):
            self.assertFalse(link.is_phone(client, "100.1.1.1", agent))


class UploadsTest(unittest.TestCase):
    def test_files_stay_inside_the_upload_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "uploads"
            paths = uploads.save([{"name": "../../.zshrc", "data": "aGk="}, {"name": "a b.pdf", "data": ""}], root)
            self.assertEqual([p.name for p in paths], ["zshrc", "a b.pdf"])
            self.assertTrue(all(p.parent.parent == root for p in paths))
            self.assertEqual(paths[0].read_bytes(), b"hi")
            if not system.WINDOWS:  # Windows has no such file modes
                self.assertEqual(paths[0].stat().st_mode & 0o777, 0o600)

    def test_too_many_too_big_or_broken_is_refused(self):
        big = base64.b64encode(b"x" * (uploads.MAX_BYTES + 1)).decode()
        for files in ([{"name": "a", "data": big}], [{"name": "a", "data": "!"}], [{}], [{"name": "a", "data": ""}] * 6):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(relay.RelayError):
                    uploads.save(files, Path(tmp))
                self.assertEqual(os.listdir(tmp), [])


class PushTest(unittest.TestCase):
    def row(self, status, summary="old"):
        return {"machine": "m", "id": "1", "title": "Fix login", "status": status, "summary": summary, "needsAction": None}

    def run_polls(self, rows, box=None, reply="All done."):
        state, out = {}, []
        for row in rows:
            out += push.events(state, [row], lambda r: (box, reply))
        return out

    def test_one_note_when_a_turn_finishes(self):
        got = self.run_polls([self.row("idle"), self.row("busy"), self.row("idle"), self.row("idle"), self.row("idle")])
        self.assertEqual([(n["title"], n["body"]) for n in got], [("Fix login replied", "All done.")])

    def test_short_pause_and_first_sight_are_quiet(self):
        self.assertEqual(self.run_polls([self.row("busy"), self.row("idle"), self.row("busy")]), [])
        self.assertEqual(self.run_polls([self.row("idle"), self.row("idle")]), [])

    def test_questions_are_reported_once(self):
        box = {"key": "k", "dialog": True, "ask": "Which one?"}
        got = self.run_polls([self.row("idle"), self.row("busy"), self.row("busy")], box=box)
        self.assertEqual([(n["title"], n["body"]) for n in got], [("Fix login is asking", "Which one?")])

    def test_only_https_subscriptions_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(push, "FOLDER", Path(tmp)):
            good = {"endpoint": "https://push.example/1", "keys": {"p256dh": "a", "auth": "b"}}
            push.subscribe(good)
            push.subscribe(good)
            self.assertEqual(push.load(), [good])
            for bad in (None, {}, dict(good, endpoint="http://127.0.0.1/x")):
                with self.assertRaises(ValueError):
                    push.subscribe(bad)


class RewindTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "project"
        patch = mock.patch.object(rewind, "STORE", Path(self.tmp.name) / "store")
        patch.start()
        self.addCleanup(patch.stop)
        write(self.root / "app.py", "one")
        write(self.root / "gone.txt", "keep me")
        write(self.root / ".env", "SECRET=1")
        write(self.root / "node_modules/x.js", "dep")

    def read(self, name):
        path = self.root / name
        return path.read_text() if path.exists() else None

    def state(self):
        return [self.read(n) for n in ("app.py", "gone.txt", "new/made.py", ".env", "node_modules/x.js")]

    def test_undo_then_redo(self):
        point = rewind.save("s", str(self.root), "change it")
        write(self.root / "app.py", "two")
        (self.root / "gone.txt").unlink()
        write(self.root / "new/made.py", "new")
        write(self.root / ".env", "SECRET=2")
        write(self.root / "node_modules/x.js", "dep2")
        self.assertEqual(rewind.apply("s", point, dry=True)["delete"], ["new/made.py"])
        self.assertEqual(self.read("app.py"), "two")  # a dry run changes nothing
        self.assertEqual(rewind.for_session("s")[0]["files"], 3)
        rewind.apply("s", point)
        self.assertEqual(self.state(), ["one", "keep me", None, "SECRET=2", "dep2"])
        self.assertFalse((self.root / "new").exists())
        self.assertTrue(rewind.for_session("s")[0]["undone"])
        now = datetime.datetime.now(datetime.timezone.utc)
        stamp = lambda seconds: (now + datetime.timedelta(seconds=seconds)).isoformat()
        chat = [{"role": "assistant", "text": "before", "at": stamp(-60)},
                {"role": "relayed", "text": "change it", "at": stamp(-2)},
                {"role": "assistant", "text": "changed", "at": stamp(-1)},
                {"role": "assistant", "text": "after undo", "at": stamp(60)}]
        self.assertEqual([m["text"] for m in rewind.hide("s", chat)], ["before", "after undo"])
        self.assertEqual(len(rewind.hide("other", chat)), 4)
        self.assertTrue(rewind.state("s"))
        rewind.apply("s", point, redo=True)
        self.assertEqual(rewind.state("s"), "")
        self.assertEqual(self.state(), ["two", None, "new", "SECRET=2", "dep2"])

    def test_large_files_and_links_are_left_alone(self):
        outside = Path(self.tmp.name) / "outside.txt"
        write(outside, "outside")
        write(self.root / "link.txt", "inside")
        with mock.patch.object(rewind, "MAX_FILE", 10):
            write(self.root / "big.bin", "x" * 50)
            point = rewind.save("s", str(self.root), "t")
            write(self.root / "big.bin", "small")
            (self.root / "link.txt").unlink()
            (self.root / "link.txt").symlink_to(outside)
            rewind.apply("s", point)
        self.assertEqual(self.read("big.bin"), "small")
        self.assertEqual(outside.read_text(), "outside")

    def test_refuses_wide_folders_and_other_sessions(self):
        with self.assertRaises(rewind.RewindError):
            rewind.save("s", str(Path.home()), "t")
        point = rewind.save("s", str(self.root), "t")
        with self.assertRaises(rewind.RewindError):
            rewind.apply("other", point)
        with self.assertRaises(rewind.RewindError):
            rewind.apply("s", "../../etc")


class NewChatTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "Documents/idea").mkdir(parents=True)
        run = mock.patch.object(system.subprocess, "run")
        self.run = run.start()
        self.addCleanup(run.stop)
        platform = mock.patch.multiple(system, MAC=True, WINDOWS=False)
        platform.start()
        self.addCleanup(platform.stop)

    def test_browse_create_and_open(self):
        (self.home / "Library").mkdir()
        (self.home / ".ssh").mkdir()
        top = newchat.folders(home=self.home)
        self.assertEqual((top["folders"], top["parent"]), (["Documents"], ""))
        made = newchat.make_folder(str(self.home / "Documents"), "next", home=self.home)
        self.assertEqual(made["parent"], str((self.home / "Documents").resolve()))
        newchat.open_chat("fix a&b", made["path"], home=self.home)
        url = self.run.call_args[0][0][1]
        self.assertTrue(url.startswith("claude://code/new?folder="))
        self.assertIn("q=fix%20a%26b", url)

    @unittest.skipIf(system.WINDOWS, "making links needs extra rights")
    def test_stays_inside_home(self):
        (self.home / ".ssh").mkdir()
        (self.home / "out").symlink_to("/etc")
        self.assertNotIn("out", newchat.folders(home=self.home)["folders"])
        for path in ("/etc", str(self.home / "out"), str(self.home / ".ssh"), str(self.home / "Documents/../..")):
            with self.assertRaises(newchat.NewChatError):
                newchat.folders(path, home=self.home)
            with self.assertRaises(newchat.NewChatError):
                newchat.open_chat("x", path, home=self.home)
        for name in ("../out", "idea", ".hidden", ""):
            with self.assertRaises(newchat.NewChatError):
                newchat.make_folder(str(self.home / "Documents"), name, home=self.home)
        with self.assertRaises(newchat.NewChatError):
            newchat.open_chat("x", str(self.home), home=self.home)
        self.run.assert_not_called()


class ImageTest(unittest.TestCase):
    def test_screenshot_from_a_tool_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "c.jsonl"
            picture = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
            odd = {"type": "image", "source": {"type": "base64", "media_type": "text/html", "data": "eA=="}}
            write(log, "\n".join(json.dumps(e) for e in [
                {"type": "assistant", "uuid": "a", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]}},
                {"type": "user", "uuid": "b", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": [odd, picture]}]}}]))
            with mock.patch.object(sessions, "_transcript_path", return_value=str(log)):
                call = sessions.messages(Path(tmp), "s")[0]
                self.assertEqual((call["images"], call["call"]), (1, "t1"))
                self.assertEqual(sessions.image(Path(tmp), "s", "t1", 0), {"type": "image/png", "data": "QUJD"})
                for bad in (("t1", 1), ("t1", -1), ("nope", 0)):
                    with self.assertRaises(KeyError):
                        sessions.image(Path(tmp), "s", *bad)


class CompactTest(unittest.TestCase):
    def test_summary_after_compacting_is_not_shown(self):
        entry = {"type": "user", "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
                 "message": {"content": "This session is being continued from a previous conversation"}}
        self.assertEqual(list(sessions._parse(entry)), [])


class LooseTest(unittest.TestCase):
    def test_only_unfinished_sentences_are_picked(self):
        got = loose.pick("Tests pass. The Air still needs the new code; the page is live. Nothing is pending.")
        self.assertEqual(got, ["The Air still needs the new code."])
        self.assertEqual(loose.pick("The dots are gone: the hero now shows the session that needs you next."), [])

    def test_latest_recap_per_recent_session(self):
        def wrap(n, recap):
            return {"type": "assistant", "uuid": "u%d" % n, "message": {"content": [
                {"type": "tool_use", "id": "w%d" % n, "name": "mcp__ccd_turn__wrap_up", "input": {"recap": recap}}]}}
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            base = home / "Library/Application Support/Claude/claude-code-sessions/a/b"
            now = int(time.time() * 1000)
            write(base / "local_1.json", {"sessionId": "local_1", "cliSessionId": "c1", "lastActivityAt": now})
            write(base / "local_2.json", {"sessionId": "local_2", "cliSessionId": "c1", "lastActivityAt": 1})
            write(home / ".claude/projects/p/c1.jsonl",
                  json.dumps(wrap(1, "Not tested.")) + "\n" + json.dumps(wrap(2, "Not committed.")))
            self.assertEqual([(r["id"], r["text"]) for r in loose.collect(home)], [("local_1", "Not committed.")])

    def test_dropped_items_are_remembered(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(loose, "STORE", Path(tmp) / "d.json"):
            loose.drop("a")
            loose.drop("a")
            self.assertEqual(loose.dropped(), ["a"])

    def test_morning_reminder_goes_once_a_day(self):
        nine = time.struct_time((2026, 12, 29, 9, 5, 0, 1, 364, 0))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(push, "FOLDER", Path(tmp)), \
                mock.patch.object(push, "send") as send:
            push.morning(lambda: 2, nine)
            push.morning(lambda: 2, nine)
        self.assertEqual(send.call_count, 1)


class LaterTest(unittest.TestCase):
    """Scheduled messages: when they go, and that they never go twice."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        patch = mock.patch.object(later, "STORE", Path(self.folder.name) / "later.json")
        patch.start()
        self.addCleanup(patch.stop)
        self.sent, self.told = [], []

    def run_at(self, now, status="idle", windows=(), deliver=None):
        later.run([{"id": "s", "status": status}], lambda sid: list(windows),
                  deliver or (lambda item: self.sent.append(item["text"])),
                  lambda item, ok: self.told.append(ok), now)

    def test_reset_times(self):
        now = time.mktime((2026, 12, 29, 22, 0, 0, 0, 0, -1))
        parts = lambda text: time.localtime(later.reset_at(text, now))[:5]
        self.assertEqual(parts("2am"), (2026, 12, 30, 2, 0))
        self.assertEqual(parts("Dec 30 at 2am"), (2026, 12, 30, 2, 0))
        self.assertEqual(parts("Jan 2, 2027 at 9:30pm"), (2027, 1, 2, 21, 30))
        self.assertEqual(parts("Jan 2 at 12am"), (2027, 1, 2, 0, 0))
        self.assertIsNone(later.reset_at("", now))
        windows = [{"label": "5-hour limit", "percent": 100, "resets": "2am"},
                   {"label": "Weekly · all models", "percent": 100, "resets": "Jan 2, 2027 at 9:30pm"}]
        self.assertEqual(later.next_reset(windows, now)[0], "Weekly · all models")

    def test_waits_for_time_and_idle_then_keeps_order(self):
        now = time.time()
        later.add("s", "t", "first", now + 100)
        later.add("s", "t", "second", now + 100)
        self.run_at(now)
        self.run_at(now + 200, status="busy")
        self.assertEqual(self.sent, [])
        self.run_at(now + 200)
        self.run_at(now + 210)  # too soon after the first
        self.assertEqual(self.sent, ["first"])
        self.run_at(now + 400)
        self.assertEqual((self.sent, later.for_session("s")), (["first", "second"], []))

    def test_waits_while_the_limit_is_still_full(self):
        now = time.time()
        later.add("s", "t", "go", now, reset=True)
        full = time.strftime("%b %d at %I:%M%p", time.localtime(now + 7200))
        self.run_at(now + 10, windows=[{"percent": 100, "resets": full}])
        self.assertEqual(self.sent, [])
        self.assertGreater(later.for_session("s")[0]["at"], (now + 7000) * 1000)

    def test_a_time_out_is_never_repeated(self):
        now = time.time()
        later.add("s", "t", "go", now)

        def timed_out(item):
            raise relay.RelayError("Timed out. Check before resending.")

        self.run_at(now + 1, deliver=timed_out)
        self.run_at(now + 9999)
        self.assertEqual((later.for_session("s")[0]["state"], self.sent, self.told), ("failed", [], [False]))

    def test_a_session_that_is_not_running_is_tried_again(self):
        now = time.time()
        later.add("s", "t", "go", now)

        def closed(item):
            raise relay.RelayError("Session is not running.")

        self.run_at(now + 1, status="stopped", deliver=closed)
        self.assertEqual(later.for_session("s")[0]["state"], "waiting")
        self.run_at(now + 1000)
        self.assertEqual(self.sent, ["go"])


class PullsTest(unittest.TestCase):
    def test_comment_noise_is_removed(self):
        body = "<!-- hidden -->Fix this.<details><summary>Prompt</summary><details>x</details>y</details>\n<sub>ok</sub>"
        self.assertEqual(pulls.clean(body), "Fix this.\nok")

    def test_checks_and_threads(self):
        said = {"author": {"login": "coderabbitai"}, "body": "Bug here", "url": "https://x"}
        pr = {"commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": [
                  {"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"},
                  {"__typename": "CheckRun", "name": "test", "status": "COMPLETED", "conclusion": "FAILURE"},
                  {"__typename": "StatusContext", "context": "deploy", "state": "PENDING"}]}}}}]},
              "reviewThreads": {"totalCount": 1, "nodes": [{"isResolved": False, "isOutdated": False, "path": "a.py",
                  "line": 3, "comments": {"totalCount": 1, "nodes": [said]}}]},
              "reviews": {"nodes": []}, "comments": {"nodes": []}}
        got = pulls.shape(pr)
        self.assertEqual([c["name"] for c in got["checks"]], ["test", "deploy", "build"])
        self.assertTrue(got["threads"][0]["bot"])

    def test_only_github_pull_requests(self):
        with self.assertRaises(pulls.PullError):
            pulls.fetch("https://example.com/o/r/pull/1")


class LoopTest(unittest.TestCase):
    """A loop goes on until the goal is verified, and always ends."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(loops, "STORE", Path(folder.name) / "loops.json")
        patch.start()
        self.addCleanup(patch.stop)
        self.sent, self.chat, self.now, self.asking, self.works = [], [], time.time(), False, True

    def send(self, loop, text):
        self.sent.append(text)
        stamp = datetime.datetime.fromtimestamp(self.now, datetime.timezone.utc).isoformat()
        self.chat.append({"role": "relayed", "text": text, "at": stamp})
        if self.works:
            self.chat.append({"role": "tool", "name": "Bash", "input": {"command": "test"}, "output": "1 failed",
                              "error": True, "at": stamp})
        self.chat.append({"role": "assistant", "text": "done", "at": stamp})

    def go(self, verdicts, passes=60, status="idle", send=None):
        verdicts = iter(verdicts)
        for _ in range(passes):
            self.now += 30
            for loop in loops._load():
                if loop["state"] != "done":
                    loops.step(loop, status, lambda sid: (self.chat, self.asking), lambda sid: False,
                               send or self.send, lambda goal, calls, reply: next(verdicts), self.now)
        return loops.for_session("s")[0]

    def test_keeps_going_until_met_and_passes_on_the_reason(self):
        loops.start("s", "t", "all green", "run tests", 5)
        got = self.go([("not", "login test fails"), ("met", "12 passed")])
        self.assertIn("run tests", self.sent[0])
        self.assertIn("login test fails", self.sent[1])
        self.assertIn("Goal met in round 2", got["note"])

    def test_ends_when_blocked_stuck_or_out_of_rounds(self):
        loops.start("s", "t", "g", "", 5)
        self.assertIn("needs you", self.go([("blocked", "no key")])["note"])
        loops.start("s", "t", "g", "", 2)
        self.assertIn("Round limit", self.go([("not", "x")] * 2)["note"])
        self.works = False
        loops.start("s", "t", "g", "", 9)
        self.assertIn("Stuck", self.go([("not", "x")] * 2)["note"])

    def test_starts_only_after_the_reset(self):
        loops.start("s", "t", "g", "", 5, self.now + 3600)
        self.go([], passes=10)
        self.assertEqual(self.sent, [])
        self.assertTrue(loops.for_session("s")[0]["startsAt"])
        self.go([("met", "")], passes=200)
        self.assertEqual(len(self.sent), 1)

    def test_the_usage_limit_does_not_end_it(self):
        loops.start("s", "t", "g", "", 5)
        self.go([], passes=1)
        self.chat[-1]["text"] = "You've hit your session limit · resets 2am"
        got = self.go([], passes=5)
        self.assertEqual((got["state"], got["round"]), ("ready", 1))

        def refused(goal, calls, reply):
            raise relay.RelayError("Could not check the goal.")

        self.now += loops.LIMIT_WAIT
        self.go([], passes=1)  # sends round 1 again
        self.assertEqual(len(self.sent), 2)
        loop = loops._load()[0]
        loop.update(state="waiting", quiet=5, at=0)
        loops._save(loop)
        self.chat[-1]["text"] = "finished"
        loops.step(loop, "idle", lambda sid: (self.chat, False), lambda sid: False, self.send, refused, self.now)
        self.assertEqual(loops.for_session("s")[0]["state"], "waiting")

    def test_checker_sees_what_was_run(self):
        self.assertIn("ERROR 1 failed", loops.evidence(
            [{"name": "Bash", "input": {"command": "test"}, "output": "1 failed", "error": True}]))

    def test_stops_for_a_question_and_for_stop(self):
        loops.start("s", "t", "g")
        self.go([], passes=1)
        self.asking = True
        self.assertIn("asking", self.go([])["note"])
        loops.start("s", "t", "g")
        loops.stop(loops.for_session("s")[0]["id"])
        self.go([])
        self.assertEqual(len(self.sent), 1)

    def test_waits_while_busy_and_never_repeats_an_unsure_send(self):
        loops.start("s", "t", "g")
        self.go([], status="busy")
        self.assertEqual(self.sent, [])

        def unsure(loop, text):
            self.sent.append(text)
            raise relay.RelayError("Timed out. Check before resending.")

        self.assertEqual(self.go([], send=unsure)["state"], "done")
        self.assertEqual(len(self.sent), 1)

    def test_limits(self):
        for goal, rounds in (("", 1), ("g", 51), ("g", 0), ("x" * 4001, 1)):
            with self.assertRaises(loops.LoopError):
                loops.start("s", "t", goal, "", rounds)


class AgentsTest(unittest.TestCase):
    def test_agent_traffic_leaves_the_chat_and_is_read_from_its_own_files(self):
        report = {"type": "user", "isMeta": True, "origin": {"kind": "peer", "senderTaskId": "abc", "body": "report"},
                  "message": {"content": "report"}}
        self.assertEqual(list(sessions._parse(report)), [])
        with tempfile.TemporaryDirectory() as tmp:
            chat = Path(tmp) / "c.jsonl"
            folder = Path(tmp) / "c" / "subagents"
            folder.mkdir(parents=True)
            (folder / "agent-a1.meta.json").write_text(json.dumps({"description": "Look around", "agentType": "Explore"}))
            (folder / "agent-a1.jsonl").write_text("\n".join(json.dumps(e) for e in [
                {"type": "user", "timestamp": "2026-12-30T10:00:00Z", "message": {"content": "Find the bug"}},
                {"type": "assistant", "timestamp": "2026-12-30T10:00:05Z", "message": {"content": [
                    {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.py"}}]}},
                {"type": "assistant", "timestamp": "2026-12-30T10:01:00Z", "message": {"content": [
                    {"type": "tool_use", "id": "t2", "name": "SubagentHandback", "input": {"message": "Fixed"}}]}}]))
            with mock.patch.object(sessions, "_transcript_path", lambda home, sid: str(chat)):
                [row] = agents.for_session(Path(tmp), "s", busy=True)
                self.assertEqual((row["title"], row["status"], row["seconds"], row["tools"]), ("Look around", "done", 60, 1))
                found = agents.detail(Path(tmp), "s", "a1", busy=False)
                self.assertEqual([i["role"] for i in found["items"]], ["prompt", "tool", "reply"])
                with self.assertRaises(KeyError):
                    agents.detail(Path(tmp), "s", "../a1", busy=False)


class AntigravityTest(unittest.TestCase):
    UUID = "0a1b2c3d-1111-2222-3333-444455556666"
    SID = "agy:" + UUID

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        root = self.home / ".gemini/antigravity"
        logs = root / "brain" / self.UUID / ".system_generated/logs"
        logs.mkdir(parents=True)
        self.log = logs / "transcript.jsonl"
        self.say(
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-30T10:00:00Z",
             "content": "<USER_REQUEST>\nFix the bug\n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-30T10:00:01Z",
             "model": "gemini-x", "tool_calls": [
                 {"name": "update_steps", "args": {"steps": json.dumps([{"title": "Look", "status": "in_progress"}])}},
                 {"name": "run_command", "args": {"CommandLine": json.dumps("ls")}}]},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "content": "OK"},
            {"step_index": 3, "source": "MODEL", "type": "GENERIC",
             "content": "Created At: now\nCompleted At: now\na.py"},
            {"step_index": 4, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-30T10:00:09Z",
             "content": "Done. See https://github.com/me/thing/pull/7"})
        db = sqlite3.connect(root / "conversation_summaries.db")
        db.execute("create table conversation_summaries (conversation_id, title, preview, last_modified_time, "
                   "workspace_uris, status, non_top_level, parent_conversation_id, has_waiting_steps, "
                   "not_fully_idle)")
        db.execute("insert into conversation_summaries values (?,?,?,?,?,?,?,?,?,?)",
                   (self.UUID, "Bug fix", "", "2026-12-30 10:00:09.000000+00:00",
                    '["file:///tmp/my%20project"]', "CASCADE_RUN_STATUS_IDLE", 0, "", 0, 0))
        db.commit()
        db.close()
        patch = mock.patch.object(antigravity, "STORE", self.home / "antigravity.json")
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def say(self, *steps):
        with open(self.log, "a") as f:
            f.write("".join(json.dumps(s) + "\n" for s in steps))

    def test_sessions_are_listed_beside_claude_ones(self):
        [row] = sessions.list_sessions(self.home)
        self.assertEqual((row["id"], row["app"], row["title"], row["folder"], row["status"], row["model"]),
                         (self.SID, "antigravity", "Bug fix", "my project", "idle", "gemini-x"))
        self.assertEqual([p["number"] for p in row["prs"]], [7])

    def test_chat_with_plan_and_tool_output(self):
        found = sessions.messages(self.home, self.SID)
        self.assertEqual([m["role"] for m in found], ["user", "plan", "tool", "assistant"])
        self.assertEqual(found[0]["text"], "Fix the bug")
        self.assertEqual((found[2]["name"], found[2]["input"]["command"], found[2]["output"]), ("Bash", "ls", "a.py"))

    def test_an_id_cannot_leave_its_folder(self):
        for bad in ("agy:../../etc", "agy:" + "-" * 36, self.UUID):
            with self.assertRaises(KeyError):
                antigravity.messages(self.home, bad)

    def test_busy_chat_is_not_sent_to(self):
        rows = [{"id": self.SID, "app": "antigravity", "status": "busy", "name": self.SID}]
        with self.assertRaises(relay.RelayError):
            relay.target(rows, self.SID)
        self.assertEqual(relay.target([dict(rows[0], status="idle")], self.SID), self.SID)

    def test_refused_after_arriving_is_never_sent_again(self):
        def command(arguments, folder):
            self.say({"step_index": 5, "type": "USER_INPUT", "content": "<USER_REQUEST>\nhello\n</USER_REQUEST>"})
            out, err = tempfile.TemporaryFile(), tempfile.TemporaryFile()
            out.write(b'{"status":"ERROR","error":"Permission \'aiplatform.endpoints.predict\' denied https://x"}\n')
            process = mock.Mock(returncode=3)
            process.poll.return_value = 3
            return process, out, err

        with mock.patch.object(antigravity, "_command", command):
            with self.assertRaises(relay.RelayError) as caught:
                antigravity.send(self.SID, "hello", self.home)
        self.assertTrue(caught.exception.delivered)
        self.assertIn("aiplatform.endpoints.predict", str(caught.exception))
        self.assertIn("no model access", str(caught.exception))
        self.assertIn("agy logout", str(caught.exception))
        self.assertIn("roles/aiplatform.user", str(caught.exception))
        self.assertNotIn("https://", str(caught.exception))
        for thread in threading.enumerate():
            if thread is not threading.current_thread() and thread.daemon:
                thread.join(2)
        self.assertEqual(sessions.messages(self.home, self.SID)[-2]["role"], "relayed")

    def test_tool_permission_errors_are_left_unchanged(self):
        for said in (
            "Permission denied, mkdir '/tmp/build'",
            "not authorized to push",
            "Permission denied (publickey)",
            "EACCES: permission denied, open 'model.json'",
            "Permission denied",
        ):
            self.assertEqual(antigravity._explain_error(said), said)
            self.assertEqual(antigravity._error_text("Antigravity could not answer: " + said),
                             "Antigravity could not answer: " + said)
            with mock.patch.object(antigravity, "find_agy", return_value="agy"), \
                    mock.patch.object(antigravity.subprocess, "run",
                                      return_value=mock.Mock(returncode=1, stdout="", stderr=said)):
                self.assertEqual(antigravity.check_model(["gemini-helium-low"]), ("error", said))

    def test_permission_error_is_explained_on_chat_and_card(self):
        raw = ("Antigravity could not answer: Permission 'aiplatform.endpoints.predict' denied "
               "Remediate access at https://console.cloud.google.com/iam")
        now = int(time.time())
        write(antigravity.STORE, {"errors": {self.UUID: {"at": now, "text": raw}}})
        [row] = sessions.list_sessions(self.home)
        self.assertIn("no model access", row["needsAction"])
        self.assertIn("agy logout", row["needsAction"])
        last = sessions.messages(self.home, self.SID)[-1]
        self.assertIn("no model access", last["text"])
        self.assertIn("roles/aiplatform.user", last["text"])

        self.say({"step_index": 5, "source": "MODEL", "type": "ERROR_MESSAGE",
                  "created_at": datetime.datetime.fromtimestamp(now + 10, datetime.timezone.utc).isoformat(),
                  "error": "Permission 'aiplatform.endpoints.predict' denied https://example.com"})
        err_msg = sessions.messages(self.home, self.SID)[-1]
        self.assertIn("no model access", err_msg["text"])
        self.assertNotIn("https://", err_msg["text"])

    def test_check_model_probes_light_model_and_cleans_up(self):
        probe_id = "11111111-2222-3333-4444-555555556666"
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "conversations" in cmd:
                return mock.Mock(returncode=0, stdout="", stderr="")
            return mock.Mock(
                returncode=0,
                stdout='warning: note {"conversation_id":"%s","status":"SUCCESS","response":"ok"}\n' % probe_id,
                stderr="",
            )

        with mock.patch.object(antigravity, "find_agy", return_value="agy"), \
                mock.patch.object(antigravity.subprocess, "run", side_effect=fake_run):
            self.assertEqual(antigravity.check_model(["gemini-pro-high", "gemini-helium-low"]), ("ok", ""))
        self.assertEqual(calls[0][calls[0].index("--model") + 1], "gemini-helium-low")
        self.assertNotIn("--app_data_dir=antigravity", calls[0])
        self.assertNotIn("--dangerously-skip-permissions", calls[0])
        self.assertNotIn("--disable-slash-commands", calls[0])
        self.assertEqual(calls[1], ["agy", "conversations", "clean", "--yes", probe_id])

    def test_check_model_detects_no_access_and_cleans_up(self):
        probe_id = "22222222-2222-3333-4444-555555556666"
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "conversations" in cmd:
                return mock.Mock(returncode=0, stdout="", stderr="")
            return mock.Mock(
                returncode=3,
                stdout=json.dumps({
                    "conversation_id": probe_id,
                    "status": "ERROR",
                    "error": "Permission 'aiplatform.endpoints.predict' denied https://console.example",
                }) + "\n",
                stderr="",
            )

        with mock.patch.object(antigravity, "find_agy", return_value="agy"), \
                mock.patch.object(antigravity.subprocess, "run", side_effect=fake_run):
            state, detail = antigravity.check_model(["gemini-helium-high"])
        self.assertEqual(state, "no_access")
        self.assertIn("aiplatform.endpoints.predict", detail)
        self.assertNotIn("https://", detail)
        self.assertEqual(calls[1], ["agy", "conversations", "clean", "--yes", probe_id])

    def test_doctor_warns_when_logged_in_but_no_model_access(self):
        with mock.patch.object(antigravity, "find_agy", return_value="agy"), \
                mock.patch.object(antigravity, "list_models", return_value=(True, ["gemini-helium-low"], "")), \
                mock.patch.object(antigravity, "check_model",
                                  return_value=("no_access", "Permission 'aiplatform.endpoints.predict' denied")), \
                mock.patch.object(cli, "_antigravity_model", return_value=None), \
                mock.patch("builtins.print") as printed:
            cli.check_antigravity(fix=False)
        output = str(printed.call_args_list)
        self.assertIn("no model access", output)
        self.assertIn("logout", output)
        self.assertIn("roles/aiplatform.user", output)

    def test_allow_rules_expand_per_os_and_block_shell_chaining_on_windows(self):
        with mock.patch.object(system, "WINDOWS", True):
            rules = antigravity._allow_rules(["gh", "az", "command(custom)", "", "  ", 123, "gh;evil", "a(b)"])
        self.assertEqual(rules[2], "command(custom)")
        self.assertEqual(len(rules), 3)
        import re
        gh_pat = rules[0][len("command(regex:"):-1]
        self.assertIsNotNone(re.fullmatch(gh_pat, "gh"))
        self.assertIsNotNone(re.fullmatch(gh_pat, "gh auth status"))
        for bad in ("ghx auth status", "gh auth status; rm -rf /", "gh && calc", "gh $(whoami)", "gh | clip", "gh > x",
                    "gh (calc)", "gh @(calc)", "gh auth (Remove-Item x)"):
            self.assertIsNone(re.fullmatch(gh_pat, bad), bad)
        with mock.patch.object(system, "WINDOWS", False):
            self.assertEqual(antigravity._allow_rules(["gh", "az", "command(custom)"]),
                             ["command(gh)", "command(az)", "command(custom)"])
        self.assertEqual(antigravity._allow_rules("gh"), [])
        self.assertEqual(antigravity._denial_error('{"denied_actions":"bad"}\n'), "")

    def test_command_passes_settings_only_when_configured_and_not_overridden(self):
        def fake_popen(args, **kwargs):
            self.seen_args = args
            return mock.Mock(poll=mock.Mock(return_value=0), returncode=0)

        with mock.patch.object(antigravity, "find_agy", return_value="agy"), \
                mock.patch.object(antigravity.subprocess, "Popen", side_effect=fake_popen):
            with mock.patch.dict(antigravity.config, {}, clear=True):
                _, out, err = antigravity._command(["--prompt=hi"], str(self.home))
                out.close(); err.close()
                self.assertNotIn("--settings", self.seen_args)
            with mock.patch.dict(antigravity.config, {"antigravity_allow_commands": ["gh"]}, clear=True), \
                    mock.patch.object(system, "WINDOWS", False):
                _, out, err = antigravity._command(["--prompt=hi"], str(self.home))
                out.close(); err.close()
                idx = self.seen_args.index("--settings")
                self.assertEqual(json.loads(self.seen_args[idx + 1]), {"permissions": {"allow": ["command(gh)"]}})
            with mock.patch.dict(antigravity.config, {
                "antigravity_allow_commands": ["gh"],
                "antigravity_flags": ["--settings", "{}"],
            }, clear=True):
                _, out, err = antigravity._command(["--prompt=hi"], str(self.home))
                out.close(); err.close()
                self.assertEqual(self.seen_args.count("--settings"), 1)

    def test_denied_actions_with_exit_zero_is_reported(self):
        def command(arguments, folder):
            self.say({"step_index": 5, "type": "USER_INPUT", "content": "<USER_REQUEST>\nrun gh\n</USER_REQUEST>"})
            out, err = tempfile.TemporaryFile(), tempfile.TemporaryFile()
            out.write(json.dumps({
                "conversation_id": self.UUID,
                "status": "SUCCESS",
                "response": "",
                "denied_actions": [{"action": "command", "display_name": "Bash"}],
            }).encode("utf-8") + b"\n")
            process = mock.Mock(returncode=0, said="")
            process.poll.return_value = 0
            return process, out, err

        with mock.patch.object(antigravity, "_command", command):
            with self.assertRaises(relay.RelayError) as caught:
                antigravity.send(self.SID, "run gh", self.home)
        self.assertTrue(caught.exception.delivered)
        self.assertIn("blocked Bash", str(caught.exception))
        self.assertIn("antigravity_allow_commands", str(caught.exception))
        for thread in threading.enumerate():
            if thread is not threading.current_thread() and thread.daemon:
                thread.join(2)
        self.assertIn("blocked Bash", sessions.messages(self.home, self.SID)[-1]["text"])


class CodexTest(unittest.TestCase):
    UUID = "01a2c885-d843-79a3-9b27-65825c107550"
    SID = "codex:" + UUID

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / ".codex").mkdir()
        patch = mock.patch.object(codex, "STORE", self.home / "codex.json")
        patch.start()
        self.addCleanup(patch.stop)
        now = int(time.time() * 1000)
        self.sql("state_5", "create table threads (id, title, name, cwd, model, source, thread_source, archived, "
                            "updated_at, updated_at_ms, rollout_path)",
                 "create table thread_spawn_edges (parent_thread_id, child_thread_id)")
        for uuid, who in ((self.UUID, "user"), ("01a2c885-0000-79a3-9b27-65825c107550", "guardian_review")):
            self.sql("state_5", ("insert into threads values (?,?,?,?,?,?,?,0,?,?,?)",
                                 (uuid, "Fix it", None, "/x/my project", "m", "vscode", who, now // 1000, now, "")))
        self.sql("thread_history_1",
                 "create table thread_items (thread_id, turn_id, item_id, rollout_ordinal, updated_at_ordinal, "
                 "created_at_ms, item_type, item_json)",
                 "create table thread_turns (thread_id, turn_id, rollout_ordinal, status, error_json, started_at, "
                 "completed_at)")
        items = [{"type": "userMessage", "content": [{"type": "text", "text": "Fix the bug"}]},
                 {"type": "commandExecution", "command": "ls", "aggregatedOutput": "a", "exitCode": 1},
                 {"type": "fileChange", "changes": [{"path": "a.py", "kind": {"type": "add"}, "diff": "+1"}]},
                 {"type": "agentMessage", "text": "See https://github.com/o/r/pull/7"}]
        for n, item in enumerate(items):
            self.sql("thread_history_1", ("insert into thread_items values (?,?,?,?,?,?,?,?)",
                                          (self.UUID, "t1", "i%d" % n, n, n, now, item["type"], json.dumps(item))))
        self.sql("thread_history_1", ("insert into thread_turns values (?,?,?,?,?,?,?)",
                                      (self.UUID, "t1", 1, "completed", None, 0, 0)))

    def sql(self, name, *statements):
        db = sqlite3.connect(str(self.home / ".codex" / (name + ".sqlite")))
        for statement in statements:
            db.execute(*statement) if isinstance(statement, tuple) else db.execute(statement)
        db.commit()
        db.close()

    def test_reads_only_the_persons_chats(self):
        [row] = codex.list_sessions(self.home)
        self.assertEqual((row["id"], row["app"], row["title"], row["folder"], row["status"]),
                         (self.SID, "codex", "Fix it", "my project", "idle"))
        self.assertEqual(row["prs"][0]["number"], 7)
        found = codex.messages(self.home, self.SID)
        self.assertEqual([(m["role"], m.get("name")) for m in found],
                         [("user", None), ("tool", "Bash"), ("tool", "Write"), ("assistant", None)])
        self.assertTrue(found[1]["error"])
        for bad in ("codex:../../etc", "codex:" + "-" * 36, self.UUID):
            with self.assertRaises(KeyError):
                codex.messages(self.home, bad)

    def test_an_open_chat_is_queued_and_a_closed_one_resumed_without_full_access(self):
        with mock.patch.object(codex, "_opened", lambda home, uuid: True), \
                mock.patch.object(codex, "_queue") as queue:
            codex.send(self.SID, "hello", self.home)
        queue.assert_called_once_with(self.UUID, "hello")
        started = []

        def spawn(arguments, prompt, folder):
            started.append((arguments, prompt))
            raise relay.RelayError("stop here")

        with mock.patch.object(codex, "_opened", lambda home, uuid: False), \
                mock.patch.object(codex, "_spawn", spawn), \
                mock.patch.dict(codex.config, {"codex_sandbox": "danger-full-access"}):
            with self.assertRaises(relay.RelayError):
                codex.send(self.SID, "--help", self.home)
        arguments, prompt = started[0]
        self.assertIn('sandbox_mode="workspace-write"', arguments)
        self.assertEqual((arguments[-1], prompt), ("-", "--help"))  # never read as an option

    def test_reset_times_can_be_read_back(self):
        when = time.time() + 3600
        self.assertAlmostEqual(later.reset_at(codex._when(when)), when, delta=60)


if __name__ == "__main__":
    unittest.main()
