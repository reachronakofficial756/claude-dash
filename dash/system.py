"""Everything that differs between macOS, Windows and Linux."""
import glob
import ipaddress
import os
import shutil
import subprocess
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"

# Keeps console windows from flashing when the server runs in the background on Windows.
QUIET = {"creationflags": 0x08000000} if WINDOWS else {}

_ENV = ("HOME", "PATH", "USER")
_WINDOWS_ENV = ("SYSTEMROOT", "SYSTEMDRIVE", "USERPROFILE", "USERNAME", "APPDATA", "LOCALAPPDATA",
                "PROGRAMDATA", "PROGRAMFILES", "HOMEDRIVE", "HOMEPATH", "TEMP", "TMP", "PATHEXT", "COMSPEC")


def clean_env():
    """A small environment, so child tools use their own saved logins and nothing inherited."""
    names = _ENV + (_WINDOWS_ENV if WINDOWS else ())
    return {k: os.environ[k] for k in names if k in os.environ}


def data_roots(home):
    """Folders that may hold the desktop app's data. Ones that do not exist simply match nothing."""
    packaged = glob.glob(str(home / "AppData/Local/Packages/Claude_*/LocalCache/Roaming"))  # Store install
    return [home / "Library/Application Support", home / "AppData/Roaming", *map(Path, sorted(packaged)),
            home / ".config"]


def find_claude(home=None):
    """The claude program: the one the desktop app ships, else one installed on its own."""
    home = home or Path.home()
    inside = "claude.exe" if WINDOWS else "claude.app/Contents/MacOS/claude"
    found = [p for root in data_roots(home) for depth in ("*", "*/*")
             for p in glob.glob(glob.escape(str(root)) + "/Claude*/claude-code*/%s/%s" % (depth, inside))]
    if found:
        return max(found, key=os.path.getmtime)
    local = home / ".local/bin" / ("claude.exe" if WINDOWS else "claude")
    return shutil.which("claude") or (str(local) if local.exists() else None)


def find_tool(name):
    """A tool such as tailscale or gh, also where background services do not have it on PATH."""
    places = {
        "tailscale": ["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/opt/homebrew/bin/tailscale",
                      "/usr/local/bin/tailscale", r"C:\Program Files\Tailscale\tailscale.exe"],
        "gh": ["/opt/homebrew/bin/gh", "/usr/local/bin/gh", r"C:\Program Files\GitHub CLI\gh.exe"],
    }.get(name, [])
    return shutil.which(name) or next((p for p in places if os.path.isfile(p)), None)


def tailscale(*args, timeout=10):
    """Run the Tailscale command, or return None if it is not installed or does not finish."""
    command = find_tool("tailscale")
    if not command:
        return None
    # without this the Mac app's program opens the app instead, when not run from a terminal
    env = dict(os.environ, TAILSCALE_BE_CLI="1")
    try:
        return subprocess.run([command, *args], env=env, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, **QUIET)
    except subprocess.TimeoutExpired as error:  # keep what it said: it may be asking for something
        said = [s.decode("utf-8", "replace") if isinstance(s, bytes) else s or ""
                for s in (error.stdout, error.stderr)]
        return subprocess.CompletedProcess([command, *args], None, *said)
    except OSError:
        return None


def tailscale_ip():
    out = tailscale("ip", "-4")
    try:
        return str(ipaddress.IPv4Address(out.stdout.split()[0])) if out and out.returncode == 0 else None
    except (IndexError, ValueError):  # it can report an error and still exit with 0
        return None


def alive(pid):
    """Whether a process is running. Never signals it: on Windows os.kill(pid, 0) sends Ctrl-C."""
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        if WINDOWS:
            import ctypes
            kernel = ctypes.windll.kernel32
            handle = kernel.OpenProcess(0x1000, False, pid)  # query limited information
            if not handle:
                return False
            code = ctypes.c_ulong()
            ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
            kernel.CloseHandle(handle)
            return bool(ok) and code.value == 259  # still active
        os.kill(pid, 0)
    except (OSError, TypeError, ValueError, OverflowError):
        return False
    return True


def open_url(url):
    if WINDOWS:
        os.startfile(url)
    else:
        subprocess.run(["open" if MAC else "xdg-open", url], check=True, timeout=15, capture_output=True)


def keep_awake():
    """Ask Windows not to idle-sleep while this process runs. macOS uses caffeinate instead."""
    if WINDOWS:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
