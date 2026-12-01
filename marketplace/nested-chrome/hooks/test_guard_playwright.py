#!/usr/bin/env python3
"""Tests for guard_playwright.py."""

import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import guard_playwright as g

STEALTH = ["--browser", "chrome", "--executable-path", "/usr/bin/google-chrome"]
PLUGIN, USER = "mcp__plugin_playwright_playwright__", "mcp__playwright-stealth__"
VIRTUAL = {":99": "/usr/bin/Xvnc :99 -desktop playwright", ":40": "Xephyr :40 -screen 10x10", ":97": "Xvfb :97",
           ":0": "/usr/bin/Xwayland :0 -rootless", ":1": "/usr/lib/xorg/Xorg :1"}


@pytest.fixture
def w(monkeypatch):
    class World:
        servers = []

        def server(self, args=(), opened=False, **env):
            self.servers = self.servers + [{"args": list(args), "env": env, "opened": opened}]

        def ask(self, tool=PLUGIN + "browser_navigate"):
            return g.why_ask(tool)
    w = World()
    monkeypatch.setattr(g, "servers", lambda: w.servers)
    monkeypatch.setattr(g, "user_server_args", lambda: {"playwright-stealth": STEALTH})
    monkeypatch.setattr(g, "x_server", lambda d: VIRTUAL.get(d, ""))
    return w


@pytest.mark.parametrize("display", [":99", ":40", ":97", ":40.0"])
def test_virtual_displays_allowed(w, display):
    w.server(DISPLAY=display)
    assert w.ask() is None


@pytest.mark.parametrize("display", [":0", ":1", ":0.0", ":55", "otherhost:0", ""])
def test_desktop_or_unknown_display_asks(w, display):
    w.server(DISPLAY=display)
    assert w.ask()


def test_no_display_at_all_asks(w):
    w.server()
    assert w.ask()


def test_wayland_socket_asks_even_with_a_virtual_display(w):
    w.server(DISPLAY=":99", WAYLAND_DISPLAY="wayland-0")
    assert w.ask()


def test_wayland_session_asks_as_chrome_tries_the_default_socket(w):
    w.server(DISPLAY=":99", XDG_SESSION_TYPE="wayland")
    assert w.ask()


def test_empty_wayland_variable_is_no_wayland(w):
    w.server(DISPLAY=":99", WAYLAND_DISPLAY="", XDG_SESSION_TYPE="x11")
    assert w.ask() is None


def test_headless_allowed(w):
    w.server(args=["--headless"], DISPLAY=":0")
    assert w.ask() is None


@pytest.mark.parametrize("args", [["--cdp-endpoint", "http://x"], ["--extension"], ["--cdp-endpoint=x"], ["--headless", "--extension"],
                                  ["--config", "x.json"], ["--headless", "--config=x.json"]])
def test_attaching_to_a_running_browser_asks(w, args):
    w.server(args=args, DISPLAY=":99")
    assert w.ask()


def test_confirmed_browser_already_open_does_not_ask_again(w):
    w.server(DISPLAY=":0", opened=True)
    assert w.ask() is None


def test_each_server_judged_on_its_own(w):
    w.server(DISPLAY=":0")
    w.server(args=STEALTH, DISPLAY=":99")
    assert w.ask(PLUGIN + "browser_navigate")
    assert w.ask(USER + "browser_navigate") is None


def test_server_not_found_asks(w):
    assert w.ask()


def test_any_of_several_candidates_on_the_desktop_asks(w):
    w.server(DISPLAY=":99")
    w.server(DISPLAY=":0")
    assert w.ask()


def test_closing_never_asks(w):
    w.server(DISPLAY=":0")
    assert w.ask(PLUGIN + "browser_close") is None


def run(stdin):
    return subprocess.run([sys.executable, g.__file__], input=stdin, capture_output=True, text=True)


def test_ask_reaches_the_user():
    # no playwright server below the test process: unknown, so ask
    r = run(json.dumps({"hook_event_name": "PreToolUse", "tool_name": PLUGIN + "browser_navigate"}))
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert (r.returncode, out["permissionDecision"]) == (0, "ask"), r.stderr
    assert "desktop" in out["permissionDecisionReason"]


def test_other_tools_untouched():
    assert run(json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash"})).stdout == ""


def test_bug_blocks():
    assert run("nonsense").returncode == 2


def test_real_process_tree(tmp_path):
    """A stand-in server below a stand-in claude, read from /proc."""
    mcp = tmp_path / "playwright-mcp"
    mcp.write_text("import sys; print('up', flush=True); sys.stdin.read()")
    p = subprocess.Popen([sys.executable, str(mcp), "--isolated"], env={"DISPLAY": ":77"}, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        p.stdout.readline()
        found = [s for s in g.servers(os.getpid()) if s["args"] == ["--isolated"]]
        assert [(s["env"].get("DISPLAY"), s["opened"]) for s in found] == [(":77", False)]
        assert not [s for s in g.servers(p.pid) if s["args"] == ["--isolated"]]
    finally:
        p.communicate()


def test_hooks_json_fails_closed():
    with open(os.path.join(os.path.dirname(g.__file__), "hooks.json")) as f:
        entry = next(e for e in json.load(f)["hooks"]["PreToolUse"] if "guard_playwright" in e["hooks"][0]["command"])
    assert entry["hooks"][0]["onFailure"] == "block"
    import re
    assert all(re.search(entry["matcher"], t + "browser_tabs") for t in (PLUGIN, USER))
