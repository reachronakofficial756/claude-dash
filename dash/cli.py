"""The `claude-dash` command."""
import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from dash import REPO, __version__, antigravity, codex, link, push, server, service, system

ARCHIVE = "https://github.com/%s/archive/refs/heads/main.zip" % REPO
HTTPS_PORT = 8443
VENV = service.DATA / "venv"


def paint(code, text):
    return "\033[%sm%s\033[0m" % (code, text) if sys.stdout.isatty() and "NO_COLOR" not in os.environ else text


def ok(text):
    print("  %s %s" % (paint("32", "✓"), text))


def warn(text, fix=""):
    print("  %s %s" % (paint("33", "!"), text))
    if fix:
        print("      " + fix)


def bad(text, fix=""):
    print("  %s %s" % (paint("31", "✗"), text))
    if fix:
        print("      " + fix)


def title(text):
    print("\n" + paint("1", text))


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty()


def explain(found):
    what, todo = link.PROBLEMS[found.state]
    warn(what + ": your phone cannot reach this computer yet")
    for line in todo:
        print("      " + line)


def open_tailscale(found):
    """Offer to open the thing that fixes the problem."""
    try:
        if found.state == "missing":
            if confirm("Open the Tailscale download page now?"):
                system.open_url(link.DOWNLOAD)
        elif found.state in ("unanswered", "logged_out", "off") and system.MAC:
            if confirm("Open the Tailscale app now?"):
                subprocess.run(["open", "-a", "Tailscale"], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        warn("Could not open it. Please do that step yourself.")


def fix_tailscale():
    """Wait for the person to sort Tailscale out, checking again each time they ask."""
    found, offered = link.check(), set()
    while not found.ok:
        explain(found)
        if not interactive():
            break
        if found.state not in offered:
            offered.add(found.state)
            open_tailscale(found)
        if input("\n  Press Enter to check again, or type s to skip for now: ").strip().lower().startswith("s"):
            break
        found = link.check()
    if found.ok:
        ok("Tailscale is connected (%s)" % found.ip)
    return found


def wait_for_phone(found, since, seconds=120):
    """Watch for the phone's first signed-in request, and help if none arrives."""
    print("\n  Waiting for your phone to open it… (Ctrl-C to skip)")
    try:
        end = time.time() + seconds
        while time.time() < end:
            if link.seen() > since:
                ok("Your phone is connected. You are all set.")
                return True
            time.sleep(1)
    except KeyboardInterrupt:
        print()
    title("Page not opening on the phone?")
    for number, tip in enumerate(link.phone_tips(link.check()), 1):
        print("  %d. %s" % (number, tip))
    print("\n  Then scan again: claude-dash phone     Full check: claude-dash doctor")
    return False


def confirm(question, default=True):
    if not sys.stdin.isatty():
        return False
    answer = input("  %s %s " % (question, "[Y/n]" if default else "[y/N]")).strip().lower()
    return default if not answer else answer.startswith("y")


def log_in(program, *command):
    """Run Claude's (or Antigravity's) own login in this terminal.

    The installer reads from /dev/tty, which the login program cannot watch on macOS
    (it stops with "EINVAL ... kqueue"), so give it the terminal's real device name."""
    stdin = None
    if not system.WINDOWS:
        try:
            stdin = open(os.ttyname(sys.stdout.fileno()))
        except OSError:
            pass
    try:
        subprocess.run([program, *(command or ("auth", "login"))], stdin=stdin)
    finally:
        if stdin:
            stdin.close()


def claude_login(claude):
    """(logged in, email) for the command-line login, which is what sends messages."""
    try:
        out = subprocess.run([claude, "auth", "status"], env=system.clean_env(), capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=30, **system.QUIET)
        data = json.loads(out.stdout)
        return bool(data.get("loggedIn")), data.get("email") or ""
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False, ""


def has_antigravity():
    return antigravity.installed() or bool(antigravity.find_agy())


def _antigravity_model():
    try:
        if server.CONFIG.exists():
            return json.loads(server.CONFIG.read_text(encoding="utf-8")).get("antigravity_model") or None
    except (OSError, ValueError, AttributeError):
        pass
    return None


def check_antigravity(fix=False):
    """Whether the phone can read Antigravity's chats and send to them."""
    agy = antigravity.find_agy()
    if not agy:
        warn("Antigravity found, but not its `agy` command: you can read chats, but not send",
             "Update Antigravity, open a chat once, then run: claude-dash doctor")
        return
    signed_in, model_ids, said = antigravity.list_models()
    command = '"%s" login' % agy
    if not signed_in and fix and confirm("Antigravity's command line is not logged in. Log in now?"):
        log_in(agy, "login")
        signed_in, model_ids, said = antigravity.list_models()
    if not signed_in:
        warn("Antigravity is not logged in: you can read chats, but not send messages",
             "Run: %s   (it said: %s)" % (command, said[:120]))
        return
    state, detail = antigravity.check_model(model_ids, _antigravity_model())
    if state == "ok":
        ok("Antigravity found, logged in, and model access works")
    elif state == "no_access":
        warn("Antigravity is logged in, but this account or project has no model access: "
             "you can read chats, but not send messages",
             '%s\n      Sign in again: "%s" logout, then "%s" login '
             '(or ask your project admin for the Vertex AI User role, roles/aiplatform.user).' % (detail, agy, agy))
    else:
        warn("Antigravity is logged in, but a test reply failed: you may not be able to send messages",
             "It said: %s" % detail[:240])


def has_codex():
    return codex.installed() or bool(codex.find_codex())


def check_codex(fix=False):
    """Whether the phone can read Codex's chats and send to them."""
    program = codex.find_codex()
    if not program:
        warn("Codex chats found, but not the `codex` command: you can read chats, but not send",
             "Install the Codex app or CLI, then run: claude-dash doctor")
        return
    signed_in, said = codex.signed_in()
    if not signed_in and fix and confirm("Codex's command line is not logged in. Log in now?"):
        log_in(program, "login")
        signed_in, said = codex.signed_in()
    if signed_in:
        ok("Codex found and logged in")
    else:
        warn("Codex is not logged in: you can read chats, but not send messages",
             'Run: "%s" login   (it said: %s)' % (program, said[:120]))


def check_apps(fix=False):
    """Claude, Codex, Antigravity or any mix. Returns False if there is none."""
    claude, other, third = system.find_claude(), has_antigravity(), has_codex()
    if not claude and not other and not third:
        bad("No Claude, Codex or Antigravity was found",
            "Install https://claude.ai/download, https://openai.com/codex or https://antigravity.google, "
            "open a chat once, then try again.")
        return False
    if claude:
        ok("Claude found")
        logged_in, email = claude_login(claude)
        command = '"%s" auth login' % claude
        if not logged_in and fix and confirm("Claude's command line is not logged in. Log in now?"):
            log_in(claude)
            logged_in, email = claude_login(claude)
        if logged_in:
            ok("Claude logged in" + (" as " + email if email else ""))
        else:
            warn("Claude is not logged in: you can read sessions, but not send messages", "Run: " + command)
    if third:
        check_codex(fix)
    if other:
        check_antigravity(fix)
    return True


def check(fix=False):
    """Print what is and is not ready. With fix=True, offer to sort problems out. Returns
    False if something the dashboard cannot work without is missing."""
    ok("Python %d.%d" % sys.version_info[:2])
    ready = check_apps(fix)
    if ready:
        if fix:
            fix_tailscale()
        else:
            found = link.check()
            ok("Tailscale is connected (%s)" % found.ip) if found.ok else explain(found)
    if not system.find_tool("gh"):
        warn("GitHub CLI (gh) not found: only the pull request view needs it", "https://cli.github.com")
    return ready


def show_phone(config, wait=False):
    """The QR code, only when scanning it can work. Returns whether it was shown."""
    title("Connect your phone")
    found = link.check()
    if not found.ok:
        explain(found)
        print("\n  Fix that, then run: claude-dash phone")
        if sys.stdout.isatty():
            print("  Until then, on this computer only: http://127.0.0.1:%d/#token=%s"
                  % (server.port_of(config), config["token"]))
        return False
    if service.probe(config) is None:
        bad("Claude Dash is not running", "Start it with: claude-dash start")
        return False
    if not service.reachable(config, found.ip):
        bad("Claude Dash is not listening on the Tailscale address %s yet" % found.ip,
            "Run: claude-dash start   If it happens again: claude-dash logs")
        return False
    url = "http://%s:%d/#token=%s" % (found.ip, server.port_of(config), config["token"])
    if not any(online for _, online in found.phones):
        warn(link.phone_tips(found)[0])
        print()
    print("  Works from anywhere, not just your Wi-Fi, while Tailscale is on here and on the phone.\n")
    print("  1. Turn on Tailscale on the phone.")
    print("  2. Scan this with the camera, or open the link.\n")
    if not sys.stdout.isatty():
        print("  The QR code holds your private token, so it is only shown in a terminal.")
        print("  Run this yourself: claude-dash phone")
        return False
    since = time.time()
    try:
        import segno
        segno.make(url, error="l").terminal(compact=True, border=2)
    except (ImportError, UnicodeEncodeError, OSError):
        print("  (No QR code on this terminal. Open the link below on your phone.)")
    print("\n  " + paint("36", url))
    print("\n  The link contains your private token. Do not share it or a screenshot of it.")
    if wait and interactive():
        wait_for_phone(found, since)
    else:
        print("  Page not opening? Check Tailscale is ON on the phone, or run: claude-dash doctor")
    return True


def need_config():
    return server.load_config()


def cmd_setup(args):
    title("Claude Dash setup")
    if not check(fix=not args.yes):
        sys.exit(1)
    config = need_config()
    title("Starting")
    service.start(config)
    ok("Running in the background" + (", and at every login" if service.starts_at_login() else ""))
    show_phone(config, wait=not args.yes)
    print("\n  Useful commands: claude-dash status, phone, stop, doctor, help\n")


def cmd_start(args):
    config = need_config()
    service.start(config)
    ok("Claude Dash is running" + (" and will start at login" if service.starts_at_login() else ""))
    found = link.check()
    if found.ok:
        print("  Connect a phone: claude-dash phone")
    else:
        explain(found)
        print("      Claude Dash picks Tailscale up by itself once it connects.")


def cmd_stop(args):
    config = need_config()
    service.stop(config)
    if service.probe(config) is None:
        ok("Stopped. It will not start at login until `claude-dash start`.")
    else:
        warn("A copy is still running in a terminal. Press Ctrl-C there.")


def cmd_run(args):
    server.main()


def report_phone(config, found, running):
    """Lines for status and doctor about whether a phone can get in."""
    if not found.ok:
        explain(found)
        return
    ok("Tailscale is connected (%s)" % found.ip)
    if running:
        if service.reachable(config, found.ip, seconds=3):
            ok("Phone address: http://%s:%d" % (found.ip, server.port_of(config)))
        else:
            bad("Not listening on the Tailscale address", "Run: claude-dash start   then: claude-dash logs")
    online = [name for name, on in found.phones if on]
    if online:
        ok("Phone on Tailscale: " + ", ".join(online))
    else:
        warn(link.phone_tips(found)[0])
    last = link.seen()
    if last:
        ok("A phone last connected " + time.strftime("%d %b at %H:%M", time.localtime(last)))
    else:
        warn("No phone has connected yet", "Run: claude-dash phone")


def cmd_status(args):
    config = need_config()
    count = service.probe(config)
    title("Claude Dash " + __version__)
    if count is None:
        bad("Not running", "Start it: claude-dash start")
    else:
        ok("Running, %d session%s" % (count, "" if count == 1 else "s"))
    ok("Starts at login") if service.starts_at_login() else warn("Does not start at login")
    report_phone(config, link.check(), count is not None)
    for peer in config.get("peers", []):
        print("    also shows: %s (%s)" % (peer["name"], peer["url"]))


def cmd_phone(args):
    show_phone(need_config(), wait=not args.no_wait)


def firewall_on():
    if not system.MAC:
        return False
    try:
        out = subprocess.run(["/usr/libexec/ApplicationFirewall/socketfilterfw", "--getglobalstate"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return "enabled" in out.stdout.lower()


def cmd_doctor(args):
    title("Checking your setup")
    ok("Python %d.%d" % sys.version_info[:2])
    ready = check_apps()
    config = need_config()
    count = service.probe(config)
    if count is None:
        bad("Server is not running", "Run: claude-dash start   (then: claude-dash logs)")
        if service.port_taken(config):
            warn("Something else is using port %d" % server.port_of(config))
    elif count:
        ok("Server is running and sees %d sessions" % count)
    elif ready:
        warn("Server is running but sees no sessions", "Open a chat in Claude, Codex or Antigravity.")
    report_phone(config, link.check(), count is not None)
    if firewall_on():
        warn("The macOS firewall is on", "If the phone cannot connect: System Settings → Network → "
             "Firewall → Options, and allow incoming connections for Python.")
    if system.WINDOWS:
        print("      If the phone cannot connect, allow Python in Windows Security → Firewall.")
    if not system.find_tool("gh"):
        warn("GitHub CLI (gh) not found: only the pull request view needs it", "https://cli.github.com")
    print()


def cmd_logs(args):
    if not service.LOG.exists():
        print("No log yet.")
        return
    lines = service.LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    print("\n".join(lines[-args.lines:]))


def tailscale(*args):
    done = system.tailscale(*args, timeout=60)
    if done is None:
        sys.exit("Tailscale is not installed: " + link.DOWNLOAD)
    said = (done.stderr + "\n" + done.stdout).strip()
    if done.returncode is None:
        sys.exit("Tailscale did not finish. It said:\n\n%s\n\nIf it shows a link, open it to allow "
                 "HTTPS, then run this again." % (said or "(nothing)"))
    if done.returncode != 0:
        sys.exit("Tailscale reported a problem:\n\n" + said)
    return done


def cmd_notifications(args):
    config = need_config()
    found = link.check()
    if not found.ok:
        explain(found)
        sys.exit(1)
    if args.action == "off":
        tailscale("serve", "--https=%d" % HTTPS_PORT, "off")
        ok("HTTPS address turned off")
        return
    if push.webpush is None:
        print("  Installing the notification library…")
        done = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "pywebpush"])
        if done.returncode != 0:
            sys.exit("Could not install pywebpush. Check your internet connection and try again.")
    if not found.name:
        sys.exit("Turn on MagicDNS at https://login.tailscale.com/admin/dns, then run this again.")
    tailscale("serve", "--bg", "--https=%d" % HTTPS_PORT, "http://127.0.0.1:%d" % server.port_of(config))
    service.start(config)
    ok("Open this on your phone and tap \"Turn on notifications\":")
    print("\n  https://%s:%d/#token=%s\n" % (found.name, HTTPS_PORT, config["token"]))
    print("  If it does not open, enable HTTPS certificates at https://login.tailscale.com/admin/dns")


def peer_problem(url, token):
    """Why the other computer cannot be read right now, or an empty string."""
    request = urllib.request.Request(url + "/api/sessions?local=1", headers={"Authorization": "Bearer " + token})
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10).close()
    except urllib.error.HTTPError as error:
        return "It refused the token." if error.code == 401 else "It answered with error %d." % error.code
    except (OSError, ValueError):
        return ("It did not answer. Check Claude Dash is running there, it is awake, and Tailscale is on "
                "on both computers.")
    return ""


def cmd_peer(args):
    config = need_config()
    peers = config.setdefault("peers", [])
    if args.action == "list":
        for peer in peers:
            print("  %s  %s" % (peer["name"], peer["url"]))
        if not peers:
            print("  No other computers added. See: claude-dash peer add --help")
        return
    if not args.name:
        sys.exit("Give the other computer a name.")
    config["peers"] = [p for p in peers if p["name"] != args.name]
    if args.action == "add":
        if not args.url or not args.url.startswith("http"):
            sys.exit("Usage: claude-dash peer add NAME http://100.x.y.z:8787")
        token = getpass.getpass("Token of %s (from `claude-dash phone` there, hidden as you type): " % args.name)
        if not token.strip():
            sys.exit("No token given.")
        config["peers"].append({"name": args.name, "url": args.url.rstrip("/"), "token": token.strip()})
        problem = peer_problem(args.url.rstrip("/"), token.strip())
        warn(problem, "Saved anyway. Check later with: claude-dash doctor") if problem else ok("Connected")
    server.save_config(config)
    if service.starts_at_login():
        service.start(config)
    ok("Saved")


def cmd_update(args):
    config = need_config()
    if (service.ROOT / ".git").exists():
        sys.exit("This copy is a git checkout. Run `git pull`, then `claude-dash start`.")
    was_on = service.starts_at_login()
    if system.WINDOWS:
        service.stop(config)  # Windows cannot replace files that are in use
    done = subprocess.run([sys.executable, "-m", "pip", "install", "--upgrade", "--force-reinstall",
                           "--no-deps", "--quiet", ARCHIVE])
    if was_on:
        subprocess.run([sys.executable, "-m", "dash", "start"])
    if done.returncode != 0:
        sys.exit("Update failed.")
    ok("Updated")


def cmd_uninstall(args):
    config = need_config()
    if not args.yes and not confirm("Stop Claude Dash and stop starting it at login?", False):
        return
    service.stop(config)
    ok("Stopped and removed from login")
    print("\n  Your settings, token, undo history and uploads are still in %s" % service.DATA)
    links = [Path.home() / ".local/bin/claude-dash", Path.home() / ".local/bin/claude-dash.cmd"]
    for link in links:
        if link.is_symlink() or link.exists():
            link.unlink()
    if system.WINDOWS:
        print("  To delete everything, run: rmdir /s /q \"%s\"" % service.DATA)
    elif confirm("Delete that folder too? Undo history and uploads cannot be recovered.", False):
        shutil.rmtree(service.DATA)
        ok("Deleted")
    elif VENV.exists():
        shutil.rmtree(VENV)
        ok("Removed the program; kept your data")


COMMANDS = [
    ("setup", cmd_setup, "check everything, start, and connect your phone"),
    ("start", cmd_start, "run in the background, now and at every login"),
    ("stop", cmd_stop, "stop, and do not start at login"),
    ("status", cmd_status, "is it running, and where"),
    ("phone", cmd_phone, "show the QR code and link for your phone"),
    ("doctor", cmd_doctor, "find out why something is not working"),
    ("logs", cmd_logs, "show the server log"),
    ("notifications", cmd_notifications, "turn phone notifications on or off"),
    ("peer", cmd_peer, "show another computer's sessions on the same page"),
    ("run", cmd_run, "run in this terminal, until Ctrl-C"),
    ("update", cmd_update, "get the latest version"),
    ("uninstall", cmd_uninstall, "remove Claude Dash"),
]


def build_parser():
    parser = argparse.ArgumentParser(
        prog="claude-dash", description="See and prompt your Claude Code, Codex and Antigravity sessions from your phone.",
        epilog="First time? Run: claude-dash setup")
    parser.add_argument("--version", action="version", version=__version__)
    subs = parser.add_subparsers(dest="command", metavar="command")
    made = {}
    for name, run, text in COMMANDS:
        made[name] = subs.add_parser(name, help=text, description=text[0].upper() + text[1:] + ".")
        made[name].set_defaults(run=run)
    made["setup"].add_argument("--yes", action="store_true", help="ask no questions")
    made["phone"].add_argument("--no-wait", action="store_true", help="do not wait for the phone")
    made["logs"].add_argument("-n", "--lines", type=int, default=40)
    made["notifications"].add_argument("action", choices=["on", "off"])
    made["peer"].add_argument("action", choices=["add", "remove", "list"])
    made["peer"].add_argument("name", nargs="?")
    made["peer"].add_argument("url", nargs="?")
    made["uninstall"].add_argument("--yes", action="store_true", help="do not ask before stopping")
    subs.add_parser("help", help="show this list")
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # old Windows consoles cannot print every symbol
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "help" or (args.command is None and server.CONFIG.exists()):
        parser.print_help()
        return
    if args.command is None:
        args = parser.parse_args(["setup"])
    try:
        args.run(args)
    except service.ServiceError as error:
        bad(str(error))
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        print()
        sys.exit(130)
    except Exception as error:  # say what to do instead of showing a traceback
        if os.environ.get("CLAUDE_DASH_DEBUG"):
            raise
        if isinstance(error, json.JSONDecodeError):
            bad("The settings file is not valid JSON: %s" % server.CONFIG,
                "Fix it, or delete it to get a new one (your phone then needs to scan again).")
        else:
            bad("Something went wrong: %s: %s" % (type(error).__name__, error),
                "Run: claude-dash doctor   For details: set CLAUDE_DASH_DEBUG=1 and try again.")
        sys.exit(1)
