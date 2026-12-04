"""The record of which browser a Claude session may use: the only thing
nested_chrome.py and hooks/guard_browser.py share. See DESIGN.md."""

import json
import os
import re


def grants_dir():
    d = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or os.path.expanduser("~/.cache"), "nested-chrome-sessions")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def grant_file(sid):
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9-]+", sid):
        return None
    return os.path.join(grants_dir(), sid + ".json")


def load_grant(sid):
    path = grant_file(sid)
    if not path:
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def save_grant(sid, grant):
    """Write the record of this session; None deletes it."""
    path = grant_file(sid)
    if not path:
        return
    if grant is None:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    with open(f"{path}.{os.getpid()}", "w") as f:
        json.dump(grant, f)
    os.replace(f.name, path)


def grant_session(sid, dest, device):
    save_grant(sid, {"dest": dest, "device": device, "selected": False})


def revoke_chrome(dest=None):
    """Delete every session's record of this Chrome, or of all of them."""
    for name in os.listdir(grants_dir()):
        sid, ext = os.path.splitext(name)
        grant = load_grant(sid) if ext == ".json" else None
        if grant and dest in (None, grant["dest"]):
            save_grant(sid, None)
