"""The `claude-dash` command."""
import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from dash import REPO, __version__, push, server, service, system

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


def confirm(question, default=True):
    if not sys.stdin.isatty():
        return False
    answer = input("  %s %s " % (question, "[Y/n]" if default else "[y/N]")).strip().lower()
    return default if not answer else answer.startswith("y")


def claude_login(claude):
    """(logged in, email) for the command-line login, which is what sends messages."""
    try:
        out = subprocess.run([claude, "auth", "status"], env=system.clean_env(), capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=30, **system.QUIET)
        data = json.loads(out.stdout)
        return bool(data.get("loggedIn")), data.get("email") or ""
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False, ""


def check(fix=False):
    """Print what is and is not ready. With fix=True, offer to log in. Returns False if
    something that the dashboard cannot work without is missing."""
    ready = True
    ok("Python %d.%d" % sys.version_info[:2])
    claude = system.find_claude()
    if not claude:
        bad("Claude desktop app not found",
            "Install it from https://claude.ai/download, open a Code session once, then try again.")
        ready = False
    else:
        ok("Claude found")
        logged_in, email = claude_login(claude)
        command = '"%s" auth login' % claude
        if not logged_in and fix and confirm("Claude's command line is not logged in. Log in now?"):
            subprocess.run([claude, "auth", "login"])
            logged_in, email = claude_login(claude)
        if logged_in:
            ok("Logged in" + (" as " + email if email else ""))
        else:
            warn("Not logged in: you can read sessions, but not send messages", "Run: " + command)
    ip = system.tailscale_ip()
    if ip:
        ok("Tailscale is connected (%s)" % ip)
    else:
        warn("Tailscale is not connected: your phone cannot reach this computer yet",
             "Install it on this computer and your phone from https://tailscale.com/download "
             "and sign in to both with the same account.")
    if not system.find_tool("gh"):
        warn("GitHub CLI (gh) not found: only the pull request view needs it", "https://cli.github.com")
    return ready


def show_phone(config):
    ip = system.tailscale_ip()
    if not ip:
        title("Connect your phone")
        warn("Tailscale is not connected yet.", "Connect it, then run: claude-dash phone")
        print("  On this computer: http://127.0.0.1:%d/#token=%s" % (server.port_of(config), config["token"]))
        return
    url = "http://%s:%d/#token=%s" % (ip, server.port_of(config), config["token"])
    title("Connect your phone")
    print("  1. Turn on Tailscale on the phone.")
    print("  2. Scan this with the camera, or open the link.\n")
    try:
        import segno
        segno.make(url, error="l").terminal(compact=True, border=2)
    except (ImportError, UnicodeEncodeError, OSError):
        pass
    print("\n  " + paint("36", url))
    print("\n  The link contains your private token. Do not share it or a screenshot of it.")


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
    show_phone(config)
    print("\n  Useful commands: claude-dash status, phone, stop, doctor, help\n")


def cmd_start(args):
    config = need_config()
    service.start(config)
    ok("Claude Dash is running" + (" and will start at login" if service.starts_at_login() else ""))
    print("  Connect a phone: claude-dash phone")


def cmd_stop(args):
    config = need_config()
    service.stop(config)
    if service.probe(config) is None:
        ok("Stopped. It will not start at login until `claude-dash start`.")
    else:
        warn("A copy is still running in a terminal. Press Ctrl-C there.")


def cmd_run(args):
    server.main()


def cmd_status(args):
    config = need_config()
    count = service.probe(config)
    title("Claude Dash " + __version__)
    if count is None:
        bad("Not running", "Start it: claude-dash start")
    else:
        ok("Running, %d session%s" % (count, "" if count == 1 else "s"))
        ip = system.tailscale_ip()
        print("    http://%s:%d" % (ip or "127.0.0.1", server.port_of(config)))
    ok("Starts at login") if service.starts_at_login() else warn("Does not start at login")
    for peer in config.get("peers", []):
        print("    also shows: %s (%s)" % (peer["name"], peer["url"]))


def cmd_phone(args):
    show_phone(need_config())


def cmd_doctor(args):
    title("Checking your setup")
    check()
    config = need_config()
    count = service.probe(config)
    if count is None:
        bad("Server is not running", "Run: claude-dash start   (then: claude-dash logs)")
    elif count:
        ok("Server is running and sees %d sessions" % count)
    else:
        warn("Server is running but sees no sessions", "Open a Code session in the Claude desktop app.")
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
        sys.exit("Tailscale is not installed or did not answer: https://tailscale.com/download")
    return done


def cmd_notifications(args):
    config = need_config()
    if args.action == "off":
        tailscale("serve", "--https=%d" % HTTPS_PORT, "off")
        ok("HTTPS address turned off")
        return
    if push.webpush is None:
        print("  Installing the notification library…")
        done = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "pywebpush"])
        if done.returncode != 0:
            sys.exit("Could not install pywebpush.")
    done = tailscale("serve", "--bg", "--https=%d" % HTTPS_PORT, "http://127.0.0.1:%d" % server.port_of(config))
    if done.returncode != 0:
        sys.exit("Tailscale could not create the HTTPS address:\n" + (done.stderr or done.stdout).strip())
    service.start(config)
    name = json.loads(tailscale("status", "--json").stdout)["Self"]["DNSName"].rstrip(".")
    ok("Open this on your phone and tap \"Turn on notifications\":")
    print("\n  https://%s:%d/#token=%s\n" % (name, HTTPS_PORT, config["token"]))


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
        prog="claude-dash", description="See and prompt your Claude desktop Code sessions from your phone.",
        epilog="First time? Run: claude-dash setup")
    parser.add_argument("--version", action="version", version=__version__)
    subs = parser.add_subparsers(dest="command", metavar="command")
    made = {}
    for name, run, text in COMMANDS:
        made[name] = subs.add_parser(name, help=text, description=text[0].upper() + text[1:] + ".")
        made[name].set_defaults(run=run)
    made["setup"].add_argument("--yes", action="store_true", help="ask no questions")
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
    except KeyboardInterrupt:
        sys.exit(130)
