#!/usr/bin/env python3
"""Tests for guard_browser.py. Run: uv run --no-project --with pytest python -m pytest -q <this file>"""

import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import guard_browser as g

SID = "11111111-2222-3333-4444-555555555555"
T = "mcp__claude-in-chrome__"


@pytest.fixture
def w(monkeypatch, tmp_path):
    class World:
        running, connected, default, tabs = True, ["NEST", "USER"], "NEST", {5}
        listed = 0

        def event(self, tool, inp=None, event="PreToolUse", out=None, sid=SID):
            return g.handle({"hook_event_name": event, "session_id": sid, "tool_name": T + tool,
                             "tool_input": inp or {}, "tool_response": out})

        def post(self, tool, out, inp=None):
            return self.event(tool, inp, "PostToolUse", [{"type": "text", "text": out}])

        def ready(self):
            self.grant()
            assert self.event("select_browser", {"deviceId": "NEST"}) is None
            assert self.post("select_browser", 'Selected browser "x".', {"deviceId": "NEST"}) is None

        def grant(self):
            g.nc.grant_session(SID, "/nested/a", "NEST")

    w = World()

    def devices():
        w.listed += 1
        return w.connected
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(g, "chrome_running", lambda dest: w.running)
    monkeypatch.setattr(g, "recorded_device", lambda dest: "NEST")
    monkeypatch.setattr(g, "connected_devices", devices)
    monkeypatch.setattr(g, "saved_default", lambda: w.default)
    monkeypatch.setattr(g.nc, "session_has_tab", lambda dest, tab: tab in w.tabs)
    monkeypatch.setattr(g, "TAB_WAIT", 0.1)
    return w


def test_no_grant_denies_everything_that_acts(w):
    for tool in ("navigate", "tabs_context_mcp", "computer", "browser_batch", "select_browser", "brand_new_tool"):
        assert "start" in w.event(tool, {"deviceId": "NEST"}), tool


def test_listing_browsers_is_allowed(w):
    assert w.event("list_connected_browsers") is None


def test_switch_browser_always_denied(w):
    w.ready()
    assert w.event("switch_browser")


def test_selecting_the_granted_browser_then_acting_is_allowed(w):
    w.ready()
    assert w.event("navigate", {"url": "https://example.com", "tabId": 5}) is None
    assert w.event("tabs_context_mcp", {"createIfEmpty": True}) is None


def test_selecting_another_browser_denied(w):
    w.ready()
    assert "NEST" in w.event("select_browser", {"deviceId": "USER"})


def test_acting_before_select_denied(w):
    w.grant()
    assert "select_browser" in w.event("navigate", {"tabId": 5})


def test_failed_select_does_not_count(w):
    w.ready()
    w.event("select_browser", {"deviceId": "NEST"})
    assert w.event("navigate", {"tabId": 5})


def test_select_whose_result_is_not_a_selection_does_not_count(w):
    w.grant()
    w.event("select_browser", {"deviceId": "NEST"})
    w.post("select_browser", 'No connected browser has deviceId "NEST".', {"deviceId": "NEST"})
    assert w.event("navigate", {"tabId": 5})


def test_nested_chrome_gone_while_the_users_is_the_only_one_left(w):
    w.ready()
    w.connected = ["USER"]
    assert "start" in w.event("tabs_context_mcp", {"createIfEmpty": True})


def test_nested_process_gone(w):
    w.ready()
    w.running = False
    assert "start" in w.event("navigate", {"tabId": 5})


def test_another_session_changed_the_saved_default(w):
    w.ready()
    w.default = "USER"
    assert "select_browser" in w.event("tabs_create_mcp")


def test_no_saved_default(w):
    w.ready()
    w.default = None
    assert w.event("tabs_create_mcp")


def test_other_session_gets_nothing_from_this_ones_grant(w):
    w.ready()
    assert w.event("navigate", {"tabId": 5}, sid="99999999-2222-3333-4444-555555555555")


def test_new_start_requires_a_new_select(w):
    w.ready()
    w.grant()
    assert w.event("navigate", {"tabId": 5})


def test_profile_whose_device_changed_since_the_grant(w, monkeypatch):
    w.ready()
    monkeypatch.setattr(g, "recorded_device", lambda dest: "OTHER")
    assert w.event("navigate", {"tabId": 5})


def test_odd_session_ids_denied(w):
    for sid in ("", None, "../../x", "a/b"):
        assert w.event("navigate", {"tabId": 5}, sid=sid), sid


def test_tabs_proven_to_be_in_the_nested_chrome(w):
    w.ready()
    assert w.post("tabs_context_mcp", '{"availableTabs":[{"tabId":5,"title":"x"}]}') is None
    assert w.event("navigate", {"tabId": 5}) is None


def test_tab_in_another_chrome_is_reported_and_stops_the_session(w):
    w.ready()
    assert "6" in w.post("tabs_context_mcp", '{"availableTabs":[{"tabId":6}]}')
    assert w.event("navigate", {"tabId": 6})


def test_created_tab_checked(w):
    w.ready()
    assert w.post("tabs_create_mcp", "Created new tab. Tab ID: 6")
    assert w.event("navigate", {"tabId": 6})


def test_tab_ids_in_page_titles_do_not_count(w):
    w.ready()
    assert w.post("tabs_context_mcp", '{"availableTabs":[{"tabId":5,"title":"my tabId: 6"}]}\n\nTab Context:\n- x') is None


def test_result_as_plain_string(w):
    w.ready()
    assert w.event("tabs_create_mcp", None, "PostToolUse", "Created new tab. Tab ID: 6")


def test_batch_may_not_choose_the_browser(w):
    w.ready()
    for name in ("switch_browser", "select_browser", T + "switch_browser"):
        assert w.event("browser_batch", {"actions": [{"name": "navigate"}, {"name": name, "input": {"deviceId": "USER"}}]})
    assert w.event("browser_batch", {"actions": [{"name": "navigate", "input": {"tabId": 5}}]}) is None
    assert w.event("browser_batch", {"actions": "nonsense"})


def test_other_tools_untouched():
    assert g.handle({"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": SID}) is None


def run_hook(stdin, env):
    return subprocess.run([sys.executable, g.__file__], input=stdin, env=env, capture_output=True, text=True)


def test_denial_reaches_the_model(tmp_path):
    r = run_hook(json.dumps({"hook_event_name": "PreToolUse", "session_id": SID, "tool_name": T + "navigate",
                             "tool_input": {}}), {**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)})
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert (r.returncode, out["permissionDecision"]) == (0, "deny")
    assert "launching-nested-chrome" in out["permissionDecisionReason"]


def test_bug_in_the_hook_blocks(tmp_path):
    r = run_hook("not json", {**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)})
    assert r.returncode == 2
    assert "Traceback" in r.stderr


@pytest.mark.parametrize("body", ["import nothing_like_this", "raise SystemExit('gone')", "def load_grant(sid): raise SystemExit(1)"])
def test_broken_launcher_blocks(tmp_path, body):
    hooks, skill = tmp_path / "hooks", tmp_path / "skills" / "launching-nested-chrome"
    hooks.mkdir()
    skill.mkdir(parents=True)
    (skill / "nested_chrome.py").write_text(body)
    with open(g.__file__) as f:
        (hooks / "guard_browser.py").write_text(f.read())
    r = subprocess.run([sys.executable, str(hooks / "guard_browser.py")], capture_output=True, text=True,
                       input=json.dumps({"hook_event_name": "PreToolUse", "session_id": SID, "tool_name": T + "navigate"}))
    assert r.returncode == 2, r.stderr


def test_bug_after_the_call_is_reported(w, monkeypatch):
    w.ready()
    monkeypatch.setattr(g.nc, "session_has_tab", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        w.post("tabs_create_mcp", "Tab ID: 5")


def test_hooks_json_fails_closed_before_the_call():
    with open(os.path.join(os.path.dirname(g.__file__), "hooks.json")) as f:
        hook = json.load(f)["hooks"]["PreToolUse"][0]["hooks"][0]
    assert hook["onFailure"] == "block"
