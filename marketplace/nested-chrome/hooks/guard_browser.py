#!/usr/bin/env python3
"""Pre/PostToolUse hook: browser tools reach only the nested Chrome that
`nested_chrome.py start` gave this session.

Why a hook: Claude Code forgets a session's selected browser when that browser
disconnects, then silently uses the saved default (shared by all sessions) or
the only browser left, which can be the user's own. So before each call the
granted Chrome must be running, connected AND the saved default; then every
way Claude Code picks a browser leads to it. Afterwards the tabs must be in
that Chrome's own session files.

Unlike the other hooks this one fails CLOSED: a bug here must not let a call
through to the user's browser.
"""

import json
import os
import re
import sys
import time
import traceback

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                os.pardir, "skills", "launching-nested-chrome"))
try:
    import nested_chrome as nc
except BaseException:
    if __name__ != "__main__":
        raise
    print("guard_browser.py cannot load nested_chrome.py, so the call is refused:\n" + traceback.format_exc(), file=sys.stderr)
    sys.exit(2)

PREFIX = "mcp__claude-in-chrome__"
TAB_WAIT = 12  # Chrome writes its session files every few seconds
START = ("Run `nested_chrome.py start` (skill launching-nested-chrome) and select_browser the deviceId it prints. "
         "Do not use any other browser.")


def chrome_running(dest):
    state = nc.load_state(dest)
    return bool(state and nc.alive(state, "chrome"))


def recorded_device(dest):
    return nc.meta(dest).get("device")


def connected_devices():
    browsers = nc.Browsers()
    try:
        return [d["deviceId"] for d in nc.list_devices(browsers)]
    finally:
        browsers.close()


def saved_default():
    home = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~")
    with open(os.path.join(home, ".claude.json")) as f:
        return (json.load(f).get("chromeExtension") or {}).get("pairedDeviceId")


def text_of(response):
    """All text of an MCP result, whichever shape it arrives in."""
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        return text_of(response.get("content", response.get("text", "")))
    if isinstance(response, list):
        return "\n".join(map(text_of, response))
    return ""


def tabs_in(tool, text):
    if tool == "tabs_create_mcp":
        return {int(t) for t in re.findall(r'[Tt]ab ?I[dD]"?: *(\d+)', text)}
    try:
        data, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
        return {t["tabId"] for t in data.get("availableTabs", [])}
    except ValueError:  # a sentence: no tabs
        return set()


def before(tool, inp, sid, grant):
    """Why this call must not go ahead, or None."""
    if tool == "list_connected_browsers":
        return None
    if tool == "switch_browser":
        return "switch_browser asks every connected browser, including the user's own. " + START
    if not grant:
        return "This session has no browser of its own yet. " + START
    dest, device = grant["dest"], grant["device"]
    if recorded_device(dest) != device or not chrome_running(dest):
        return f"{os.path.basename(dest)} is no longer running as it was. " + START
    if tool == "select_browser":
        if inp.get("deviceId") != device:
            return f"This session's browser is {device}; any other one may be the user's own."
        nc.save_grant(sid, {**grant, "selected": False})  # set again once it succeeded
        return None
    select = f"Call select_browser with deviceId {device}, then repeat this call."
    if not grant["selected"]:
        return "No browser is selected in this session. " + select
    if tool == "browser_batch":
        actions = inp.get("actions")
        if not isinstance(actions, list) or not all(isinstance(a, dict) for a in actions):
            return "browser_batch: cannot read its actions."
        if any(str(a.get("name", "")).removeprefix(PREFIX) in ("select_browser", "switch_browser") for a in actions):
            return "browser_batch must not choose the browser."
    if saved_default() != device:
        return "Another session changed Claude Code's default browser. " + select
    if device not in connected_devices():
        return f"{os.path.basename(dest)} is not connected, so this call could reach another browser. " + START
    return None


def after(tool, text, sid, grant):
    """What to tell the model about a call that was made, or None."""
    if not grant:
        return None
    if tool == "select_browser":
        if text.startswith("Selected browser"):
            nc.save_grant(sid, {**grant, "selected": True})
        return None
    if tool not in ("tabs_context_mcp", "tabs_create_mcp"):
        return None
    missing, end = tabs_in(tool, text), time.time() + TAB_WAIT
    while missing := {t for t in missing if not nc.session_has_tab(grant["dest"], t)}:
        if time.time() >= end:
            nc.save_grant(sid, {**grant, "selected": False})
            return (f"Tabs {sorted(missing)} are NOT in {os.path.basename(grant['dest'])}: they may be in the user's own "
                    "browser. Do not act on them or close them; tell the user. " + START)
        time.sleep(0.2)
    return None


def handle(event):
    name = event.get("tool_name", "")
    if not name.startswith(PREFIX):
        return None
    tool, sid = name[len(PREFIX):], event.get("session_id")
    grant = nc.load_grant(sid)
    if event["hook_event_name"] == "PreToolUse":
        return before(tool, event.get("tool_input") or {}, sid, grant)
    return after(tool, text_of(event.get("tool_response")), sid, grant)


def main():
    event = json.load(sys.stdin)
    reason = handle(event)
    if not reason:
        return
    if event["hook_event_name"] == "PreToolUse":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    else:
        print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    try:
        main()
    except BaseException:  # sys.exit() in the launcher too
        print("guard_browser.py failed, so the call is refused (it could reach the wrong browser):\n"
              + traceback.format_exc(), file=sys.stderr)
        sys.exit(2)
