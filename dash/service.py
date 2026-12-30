"""Run the server in the background, and start it again at login.

macOS: a LaunchAgent. Windows: a per-user Run entry. Neither needs administrator rights."""
import json
import os
import plistlib
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from dash import server, system

ROOT = Path(__file__).resolve().parent.parent  # the folder that holds the dash package
DATA = Path.home() / ".claude-dash"
LOG = DATA / "server.log"
LABEL = "com.claude-dash.server"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "ClaudeDash"


class ServiceError(Exception):
    pass


def probe(config, host="127.0.0.1"):
    """The number of sessions the running server reports, or None if it does not answer."""
    request = urllib.request.Request(
        "http://%s:%d/api/sessions?local=1" % (host, server.port_of(config)),
        headers={"Authorization": "Bearer " + config["token"]})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=10) as response:
            return len(json.load(response)["sessions"])
    except (OSError, ValueError, KeyError, urllib.error.URLError):
        return None


def port_taken(config):
    try:
        socket.create_connection(("127.0.0.1", server.port_of(config)), timeout=2).close()
    except OSError:
        return False
    return True


def last_log(lines=8):
    try:
        return "\n".join(LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def reachable(config, ip, seconds=15):
    """Whether the server answers on the Tailscale address, giving it time to start listening."""
    end = time.time() + seconds
    while True:
        if probe(config, ip) is not None:
            return True
        if time.time() > end:
            return False
        time.sleep(1)


def _launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def _plist(keep_awake):
    program = [sys.executable, "-X", "utf8", "-m", "dash", "run"]
    if keep_awake:
        program = ["/usr/bin/caffeinate", "-i"] + program
    path = os.pathsep.join([os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"])
    env = {"HOME": str(Path.home()), "PATH": path, "PYTHONPATH": str(ROOT)}
    if os.environ.get("USER"):
        env["USER"] = os.environ["USER"]
    return {"Label": LABEL, "ProgramArguments": program, "EnvironmentVariables": env,
            "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 15,
            "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG)}


def _windows_command():
    """A small script that points Python at the package and sends output to the log."""
    launcher = DATA / "launch.pyw"
    launcher.write_text(
        "import sys\n"
        "sys.path.insert(0, %r)\n"
        "sys.stdout = sys.stderr = open(%r, 'a', buffering=1, encoding='utf-8')\n"
        "from dash import server\n"
        "server.main()\n" % (str(ROOT), str(LOG)), encoding="utf-8")
    windowless = Path(sys.executable).with_name("pythonw.exe")
    return [str(windowless if windowless.exists() else sys.executable), "-X", "utf8", str(launcher)]


def _run_entry(value=None, remove=False):
    """Read, write or remove the Windows start-at-login entry."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            if remove:
                winreg.DeleteValue(key, RUN_NAME)
            elif value:
                winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, value)
            else:
                return winreg.QueryValueEx(key, RUN_NAME)[0]
        except FileNotFoundError:
            return None


def starts_at_login():
    if system.WINDOWS:
        return bool(_run_entry())
    return system.MAC and PLIST.exists()


def _kill_recorded():
    try:
        pid = int(server.PIDFILE.read_text())
    except (OSError, ValueError):
        return
    if system.WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    elif system.alive(pid):
        os.kill(pid, signal.SIGTERM)
    server.PIDFILE.unlink(missing_ok=True)


def _wait(config, up, seconds=20):
    for _ in range(seconds * 2):
        if (probe(config) is not None) == up:
            return True
        time.sleep(0.5)
    return False


def start(config):
    """Start in the background and at every login. Safe to call when already running."""
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    stop(config)
    if probe(config) is not None:
        raise ServiceError("Claude Dash is already running in a terminal. Press Ctrl-C there, then start again.")
    if port_taken(config):
        raise ServiceError("Another program is using port %d, or an older copy with a different token is "
                           "running. Close it, or add \"port\": %d to %s."
                           % (server.port_of(config), server.port_of(config) + 1, server.CONFIG))
    if LOG.exists() and LOG.stat().st_size > 1_000_000:
        LOG.unlink()
    LOG.touch(mode=0o600)
    if system.MAC:
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        with open(PLIST, "wb") as f:
            plistlib.dump(_plist(config.get("keep_awake", True)), f)
        done = _launchctl("bootstrap", "gui/%d" % os.getuid(), str(PLIST))
        if done.returncode != 0:
            raise ServiceError("macOS did not start the service: " + done.stderr.strip())
    elif system.WINDOWS:
        command = _windows_command()
        _run_entry(subprocess.list2cmdline(command))
        subprocess.Popen(command, creationflags=0x00000008 | 0x00000200, close_fds=True)
    else:
        with open(LOG, "a") as log:
            subprocess.Popen([sys.executable, "-X", "utf8", "-m", "dash", "run"], stdout=log, stderr=log,
                             env=dict(os.environ, PYTHONPATH=str(ROOT)), start_new_session=True)
    if not _wait(config, up=True):
        raise ServiceError("The server did not come up. Its log says:\n\n%s\n\nMore: claude-dash logs" % last_log())


def stop(config):
    """Stop the background server and no longer start it at login."""
    if system.MAC:
        if PLIST.exists():
            _launchctl("bootout", "gui/%d" % os.getuid(), str(PLIST))
            PLIST.unlink(missing_ok=True)
            _wait(config, up=False, seconds=10)
    else:
        if system.WINDOWS:
            _run_entry(remove=True)
        if probe(config) is not None:  # only then is the recorded process really ours
            _kill_recorded()
            _wait(config, up=False, seconds=10)
