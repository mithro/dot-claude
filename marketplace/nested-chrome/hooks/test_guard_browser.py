#!/usr/bin/env python3
"""Tests for guard_browser.py; DESIGN.md is the specification."""

import json
import os
import re
import shutil
import subprocess
import sys

import pytest

HOOKS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HOOKS)
import guard_browser as g

SID = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-2222-3333-4444-555555555555"
T = "mcp__claude-in-chrome__"
SKILL = "launching-nested-chrome"


@pytest.fixture
def w(monkeypatch, tmp_path):
    """A session; the hook may not start any process."""
    class World:
        def event(self, tool, inp=None, event="PreToolUse", out=None, sid=SID):
            return g.handle({"hook_event_name": event, "session_id": sid, "tool_name": T + tool,
                             "tool_input": inp or {}, "tool_response": out})

        def record(self):  # as `start` does
            g.grants.grant_session(SID, "/nested/a", "NEST")

        def select(self, out='Selected browser "x".'):
            assert self.event("select_browser", {"deviceId": "NEST"}) is None
            self.event("select_browser", {"deviceId": "NEST"}, "PostToolUse", [{"type": "text", "text": out}])

        def ready(self):
            self.record()
            self.select()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    def no_process(*a, **k):
        raise AssertionError("the hook started a process")
    monkeypatch.setattr(subprocess, "Popen", no_process)
    return World()


ACTING = ("navigate", "tabs_context_mcp", "tabs_create_mcp", "computer", "browser_batch", "brand_new_tool")


@pytest.mark.parametrize("tool", ACTING + ("select_browser", "list_connected_browsers"))
def test_nothing_set_up_refuses_and_names_the_skill(w, tool):
    assert SKILL in w.event(tool, {"deviceId": "NEST", "actions": []})


def test_listing_allowed_once_set_up(w):
    w.record()
    assert w.event("list_connected_browsers") is None


@pytest.mark.parametrize("tool", ACTING)
def test_set_up_but_not_selected_refuses_and_names_the_id(w, tool):
    w.record()
    assert "NEST" in w.event(tool, {"actions": []})


@pytest.mark.parametrize("tool", ACTING)
def test_selected_allows(w, tool):
    w.ready()
    assert w.event(tool, {"actions": []}) is None


def test_selecting_another_id_refused(w):
    w.ready()
    assert "NEST" in w.event("select_browser", {"deviceId": "USER"})
    assert "NEST" in w.event("select_browser", {})


def test_refused_select_does_not_undo_the_selection(w):
    w.ready()
    w.event("select_browser", {"deviceId": "USER"})
    assert w.event("navigate") is None


def test_select_that_never_answers_does_not_count(w):
    w.ready()
    w.event("select_browser", {"deviceId": "NEST"})
    assert w.event("navigate")


def test_select_that_fails_does_not_count(w):
    w.record()
    w.select('No connected browser has deviceId "NEST".')
    assert w.event("navigate")


def test_select_result_as_plain_string(w):
    w.record()
    w.event("select_browser", {"deviceId": "NEST"})
    w.event("select_browser", {"deviceId": "NEST"}, "PostToolUse", 'Selected browser "x".')
    assert w.event("navigate") is None


def test_late_result_of_another_id_does_not_count(w):
    w.record()
    w.event("select_browser", {"deviceId": "OLD"}, "PostToolUse", 'Selected browser "x".')
    assert w.event("navigate")


def test_switch_browser_always_refused(w):
    assert SKILL in w.event("switch_browser")
    w.ready()
    assert "NEST" in w.event("switch_browser")


@pytest.mark.parametrize("name", ["switch_browser", "select_browser", T + "switch_browser"])
def test_batch_may_not_choose_the_browser(w, name):
    w.ready()
    assert "NEST" in w.event("browser_batch", {"actions": [{"name": "navigate"}, {"name": name}]})


def test_batch_that_cannot_be_read_refused(w):
    w.ready()
    assert w.event("browser_batch", {"actions": "nonsense"})


def test_new_start_needs_a_new_select(w):
    w.ready()
    w.record()
    assert w.event("navigate")


def test_record_is_for_one_session(w):
    w.ready()
    assert SKILL in w.event("navigate", sid=OTHER)


@pytest.mark.parametrize("sid", ["", None, "../../x", "a/b", "a\n"])
def test_odd_session_ids_refused(w, sid):
    assert w.event("navigate", sid=sid)


def test_chrome_being_dead_is_not_the_hooks_business(w):
    w.ready()  # /nested/a does not even exist
    assert w.event("navigate") is None


def test_session_start_deletes_only_its_own_record(w):
    w.ready()
    g.handle({"hook_event_name": "SessionStart", "session_id": OTHER})
    assert w.event("navigate") is None
    g.handle({"hook_event_name": "SessionStart", "session_id": SID})
    assert SKILL in w.event("navigate")


def test_other_tools_untouched(w):
    assert g.handle({"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": SID}) is None


def run_hook(stdin, env, hook=g.__file__):
    return subprocess.run([sys.executable, hook], input=stdin, env=env, capture_output=True, text=True)


CALL = json.dumps({"hook_event_name": "PreToolUse", "session_id": SID, "tool_name": T + "navigate", "tool_input": {}})


def test_refusal_reaches_the_model(tmp_path):
    r = run_hook(CALL, {**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)})
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert (r.returncode, out["permissionDecision"]) == (0, "deny")
    assert SKILL in out["permissionDecisionReason"]


def test_bug_blocks(tmp_path):
    r = run_hook("not json", {**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)})
    assert r.returncode == 2
    assert "Traceback" in r.stderr


def test_unreadable_record_blocks(tmp_path):
    (tmp_path / "nested-chrome-sessions").mkdir()
    (tmp_path / "nested-chrome-sessions" / f"{SID}.json").write_text("{")
    assert run_hook(CALL, {**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)}).returncode == 2


@pytest.mark.parametrize("body", [None, "import nothing_like_this", "raise SystemExit('gone')", "def load_grant(sid): raise SystemExit(1)"])
def test_missing_or_broken_grants_module_blocks(tmp_path, body):
    hooks, skill = tmp_path / "hooks", tmp_path / "skills" / SKILL
    hooks.mkdir()
    skill.mkdir(parents=True)
    if body:
        (skill / "grants.py").write_text(body)
    shutil.copy(g.__file__, hooks)
    r = run_hook(CALL, os.environ, str(hooks / "guard_browser.py"))
    assert r.returncode == 2, r.stderr


def test_hook_does_not_load_the_launcher():
    r = subprocess.run([sys.executable, "-X", "importtime", g.__file__], input=CALL, capture_output=True, text=True)
    assert "grants" in r.stderr
    assert not re.search(r"nested_chrome|subprocess|sqlite3", r.stderr)


def test_hooks_json():
    with open(os.path.join(HOOKS, "hooks.json")) as f:
        hooks = json.load(f)["hooks"]
    pre = next(e for e in hooks["PreToolUse"] if "guard_browser" in e["hooks"][0]["command"])
    assert pre["matcher"] == T + ".*" and pre["hooks"][0]["onFailure"] == "block"
    assert [e["matcher"] for e in hooks["PostToolUse"]] == [T + "select_browser"]
    # not compact: that is the same session going on
    assert set(hooks["SessionStart"][0]["matcher"].split("|")) == {"startup", "resume", "fork"}
