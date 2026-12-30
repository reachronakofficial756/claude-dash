"""Whether a phone can reach this computer over Tailscale, and what to do when it cannot."""
import json
from pathlib import Path

from dash import system

SEEN = Path.home() / ".claude-dash/phone-seen"  # touched when a phone makes a signed-in request
DOWNLOAD = "https://tailscale.com/download"

# state -> (what is wrong, what to do)
PROBLEMS = {
    "missing": ("Tailscale is not installed on this computer",
                ["Install it from " + DOWNLOAD + ", then open it and sign in."]),
    "unanswered": ("Tailscale is installed but not answering",
                   ["Open the Tailscale app on this computer and wait for it to connect."]),
    "logged_out": ("Tailscale is not signed in on this computer",
                   ["Open the Tailscale app and sign in (or run: tailscale up)."]),
    "off": ("Tailscale is switched off on this computer",
            ["Open the Tailscale menu (menu bar or system tray) and choose Connect, or run: tailscale up"]),
    "approval": ("This computer is waiting to be approved in your Tailscale network",
                 ["Approve it at https://login.tailscale.com/admin/machines (or ask your admin)."]),
    "starting": ("Tailscale is still starting", ["Wait a few seconds and check again."]),
}
STATES = {"NeedsLogin": "logged_out", "NoState": "starting", "Starting": "starting", "Stopped": "off",
          "NeedsMachineAuth": "approval", "Running": "ok"}


class Link:
    def __init__(self, state, ip=None, name="", account="", phones=()):
        self.state, self.ip, self.name, self.account, self.phones = state, ip, name, account, list(phones)

    @property
    def ok(self):
        return self.state == "ok"


def read(data):
    """Turn `tailscale status --json` into a Link."""
    state = STATES.get(data.get("BackendState"), "unanswered")
    me = data.get("Self") or {}
    ip = next((a for a in me.get("TailscaleIPs") or [] if "." in a), None)
    if state == "ok" and not ip:
        state = "starting"
    phones = [(p.get("HostName") or "phone", bool(p.get("Online")))
              for p in (data.get("Peer") or {}).values() if str(p.get("OS")).lower() in ("ios", "ipados", "android")]
    return Link(state, ip, str(me.get("DNSName") or "").rstrip("."),
                (data.get("CurrentTailnet") or {}).get("Name") or "", phones)


def check():
    if not system.find_tool("tailscale"):
        return Link("missing")
    out = system.tailscale("status", "--json")
    try:
        if out is None or out.returncode is None:
            return Link("unanswered")
        return read(json.loads(out.stdout))
    except (ValueError, AttributeError, TypeError):
        return Link("unanswered")


def phone_tips(link):
    """Why a phone may not open the page, most likely first, using what Tailscale reports."""
    same = " with the same account as this computer" + (" (%s)" % link.account if link.account else "")
    if not link.phones:
        tips = ["No phone is in your Tailscale network yet. Install the Tailscale app on the phone, "
                "sign in%s, and switch it on." % same]
    elif not any(online for _, online in link.phones):
        names = ", ".join(name for name, _ in link.phones)
        tips = ["Tailscale looks switched off on your phone (%s). Open the Tailscale app there and "
                "switch it on." % names]
    else:
        tips = ["Check the Tailscale switch is on, on the phone you are using, signed in%s." % same]
    tips += ["Turn off any other VPN on the phone. Only one can be on at a time.",
             "Open the link in Safari or Chrome. Type http, not https.",
             "Keep this computer awake, and if its firewall asks about Python, choose Allow."]
    return tips


def is_phone(client, server, agent):
    """A request from another device, not this computer or another computer's dashboard."""
    return client not in (server, "127.0.0.1", "::1") and not str(agent).startswith("Python-urllib")


def seen():
    try:
        return SEEN.stat().st_mtime
    except OSError:
        return 0
