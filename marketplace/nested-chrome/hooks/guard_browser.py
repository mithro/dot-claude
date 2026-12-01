#!/usr/bin/env python3
"""Hook: Claude in Chrome tools are used only with the browser that the
launching-nested-chrome skill set up for this session (DESIGN.md).

It only compares the call with the record `nested_chrome.py start` wrote. It
starts, probes and repairs nothing; that is the skill's job, to which every
refusal points. Fails CLOSED, unlike the other hooks: a bug here must not let
a call through to the user's own browser.
"""

import json
import os
import sys
import traceback

PREFIX = "mcp__claude-in-chrome__"
SKILL = ("Use the launching-nested-chrome skill: run `nested_chrome.py start`, then select_browser the deviceId it "
         "prints. Do not use any other browser.")


def text_of(response):
    """All text of an MCP result, whichever shape it arrives in."""
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        return text_of(response.get("content", response.get("text", "")))
    if isinstance(response, list):
        return "\n".join(map(text_of, response))
    return ""


def chooses_browser(inp):
    actions = inp.get("actions")
    return (not isinstance(actions, list) or not all(isinstance(a, dict) for a in actions)
            or any(str(a.get("name", "")).removeprefix(PREFIX) in ("select_browser", "switch_browser") for a in actions))


def before(tool, inp, sid, grant):
    """Why this call is refused, or None."""
    if not grant:
        return "No Chrome is set up for this session. " + SKILL
    device = grant["device"]
    select = f"Call select_browser with deviceId {device}. If that fails: {SKILL}"
    if tool == "list_connected_browsers":
        return None
    if tool == "select_browser":
        if inp.get("deviceId") != device:
            return "That is not the browser set up for this session. " + select
        grants.save_grant(sid, {**grant, "selected": False})  # until it succeeded
        return None
    if tool == "switch_browser" or tool == "browser_batch" and chooses_browser(inp):
        return f"{tool} must not choose the browser. " + select
    if not grant["selected"]:
        return "The browser set up for this session is not selected. " + select
    return None


def handle(event):
    sid = event.get("session_id")
    if event["hook_event_name"] == "SessionStart":
        grants.save_grant(sid, None)
        return None
    name, inp = event.get("tool_name", ""), event.get("tool_input") or {}
    if not name.startswith(PREFIX):
        return None
    tool, grant = name[len(PREFIX):], grants.load_grant(sid)
    if event["hook_event_name"] == "PreToolUse":
        return before(tool, inp, sid, grant)
    if (tool == "select_browser" and grant and inp.get("deviceId") == grant["device"]
            and text_of(event.get("tool_response")).startswith("Selected browser")):
        grants.save_grant(sid, {**grant, "selected": True})
    return None


def main():
    reason = handle(json.load(sys.stdin))
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))


try:
    sys.dont_write_bytecode = True
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "skills", "launching-nested-chrome"))
    import grants
    if __name__ == "__main__":
        main()
except BaseException:  # a sys.exit() too
    if __name__ != "__main__":
        raise
    print("guard_browser.py failed, so the call is refused (it could reach the wrong browser):\n"
          + traceback.format_exc(), file=sys.stderr)
    sys.exit(2)
