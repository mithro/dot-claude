#!/usr/bin/env python3
"""PreToolUse hook: Playwright opens nothing on the user's desktop unless the
user confirms. Headless or on a virtual or nested X display it runs freely.

Judges the running MCP server's own arguments and environment, since the
configuration may have changed after it started. Anything it cannot establish
counts as the desktop. Fails closed, like guard_browser.py.
"""

import glob
import json
import os
import re
import sys
import traceback

VIRTUAL = {"Xephyr", "Xvfb", "Xvnc", "Xtigervnc"}
# Attach to a running browser, or set things this hook does not read.
OPAQUE = ("--cdp-endpoint", "--extension", "--config")


def read(path):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def process_tree():
    """pid -> parent pid"""
    tree = {}
    for path in glob.glob("/proc/[0-9]*/stat"):
        fields = read(path).rpartition(")")[2].split()
        if fields:
            tree[int(path.split("/")[2])] = int(fields[1])
    return tree


def ancestors(pid, tree):
    while pid in tree:
        yield pid
        pid = tree[pid]


def claude_pid(tree):
    """The nearest ancestor that runs Claude Code."""
    return next((p for p in ancestors(os.getppid(), tree)
                 if os.path.basename(read(f"/proc/{p}/cmdline").split("\0")[0]) == "claude"), None)


def servers(root=None):
    """The Playwright MCP servers below this session's Claude Code process."""
    tree = process_tree()
    root = root or claude_pid(tree)
    found = []
    for pid in tree:
        argv = read(f"/proc/{pid}/cmdline").split("\0")[:-1]
        at = next((i for i, a in enumerate(argv[:2]) if os.path.basename(a) == "playwright-mcp"), None)
        if at is None or pid == root or root not in ancestors(pid, tree):
            continue
        env = dict(v.split("=", 1) for v in read(f"/proc/{pid}/environ").split("\0") if "=" in v)
        found.append({"args": argv[at + 1:], "opened": pid in tree.values(),
                      "env": {k: env[k] for k in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE") if k in env}})
    return found


def user_server_args():
    """name -> arguments after the package, of the user's own MCP servers"""
    home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~")
    out = {}
    for name, s in json.loads(read(os.path.join(home, ".claude.json")) or "{}").get("mcpServers", {}).items():
        args = s.get("args", [])
        at = next((i for i, a in enumerate(args) if "@playwright/mcp" in a), None)
        if at is not None:
            out[name] = args[at + 1:]
    return out


def x_server(display):
    """Command line of the X server of this local display."""
    for path in glob.glob("/proc/[0-9]*/cmdline"):
        argv = read(path).split("\0")
        if os.path.basename(argv[0]).startswith("X") and display in argv[1:]:
            return " ".join(argv)
    return ""


def off_desktop(s):
    args, env = s["args"], s["env"]
    if any(a.split("=")[0] in OPAQUE for a in args):
        return False
    if "--headless" in args:
        return True
    if env.get("WAYLAND_DISPLAY") or env.get("XDG_SESSION_TYPE") == "wayland":
        return False  # Chrome may prefer Wayland, whatever DISPLAY says
    m = re.fullmatch(r"(:\d+)(\.\d+)?", env.get("DISPLAY", ""))
    server = x_server(m[1]) if m else ""
    return bool(server) and os.path.basename(server.split()[0]) in VIRTUAL


def why_ask(tool):
    m = re.fullmatch(r"mcp__(.*[Pp]laywright.*?)__(browser_\w+)", tool)
    if not m or m[2] == "browser_close":
        return None
    configured = user_server_args()
    if m[1] in configured:
        mine = [s for s in servers() if s["args"] == configured[m[1]]]
    else:  # a plugin's
        mine = [s for s in servers() if s["args"] not in configured.values()]
    if mine and all(s["opened"] or off_desktop(s) for s in mine):
        return None
    where = ", ".join(sorted({f"DISPLAY={s['env'].get('DISPLAY')} WAYLAND_DISPLAY={s['env'].get('WAYLAND_DISPLAY')}"
                              for s in mine})) or "its server was not found"
    return f"Playwright would open a browser on your desktop, or might ({where}). Allow it?"


def main():
    event = json.load(sys.stdin)
    reason = why_ask(event.get("tool_name", ""))
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                                 "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        print("guard_playwright.py failed, so the call is refused (it could open on the user's desktop):\n"
              + traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
