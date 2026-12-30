"""Save files sent from the phone, so a session can open them by path."""
import base64
import binascii
import re
import secrets
from pathlib import Path

from dash import relay

MAX_BYTES = 10 * 1024 * 1024  # all files in one message
MAX_FILES = 5


def _safe(name):
    """A bare file name: no folders, no hidden files, no odd characters."""
    name = re.sub(r"[^\w.\- ]", "_", Path(str(name).replace("\\", "/")).name).lstrip(". ")
    return name[-100:] or "file"


def save(files, root):
    """Write [{name, data: base64}] under a fresh private folder and return the paths."""
    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise relay.RelayError("Attach up to %d files." % MAX_FILES)
    try:
        decoded = [(_safe(f["name"]), base64.b64decode(f["data"], validate=True)) for f in files]
    except (KeyError, TypeError, binascii.Error):
        raise relay.RelayError("Could not read the attached file.")
    if sum(len(data) for _, data in decoded) > MAX_BYTES:
        raise relay.RelayError("Files are over %d MB." % (MAX_BYTES // 1024 // 1024))
    paths = []
    for name, data in decoded:
        folder = root / secrets.token_hex(4)  # one each, so equal names cannot collide
        folder.mkdir(mode=0o700, parents=True)
        path = folder / name
        path.touch(mode=0o600)
        path.write_bytes(data)
        paths.append(path)
    return paths
