#!/usr/bin/env python3
"""Tests for the nested-chrome hooks: hooks.json runs guard.sh, which runs
`claude-chrome guard` and, when claude-chrome is missing, denies browser
tools with the install hint. The guard's own decisions are tested in
mithro/go-claude-profile; the last tests run the real binary when one is on
PATH (or named by CLAUDE_CHROME_TEST_BIN), against an empty fake home."""

import json
import os
import re
import shutil
import subprocess

import pytest

HOOKS = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HOOKS, "guard.sh")
SID = "11111111-2222-3333-4444-555555555555"
INSTALL_URL = "https://github.com/mithro/go-claude-profile#install"
PREFERRED = "/usr/bin/claude-chrome"


def hooks_json():
    with open(os.path.join(HOOKS, "hooks.json")) as f:
        return json.load(f)["hooks"]


def commands_for(event, tool):
    """The hooks hooks.json runs for TOOL (or a SessionStart source) on EVENT."""
    return [h for entry in hooks_json().get(event, [])
            if re.fullmatch(entry["matcher"], tool) for h in entry["hooks"]]


def run(event_name, env, tool="mcp__claude-in-chrome__navigate", guard=GUARD):
    ev = {"hook_event_name": event_name, "session_id": SID, "tool_name": tool,
          "tool_input": {"url": "https://example.com"}}
    return subprocess.run(["/bin/sh", str(guard), event_name], input=json.dumps(ev),
                          env=env, capture_output=True, text=True, timeout=30)


def guard_preferring(tmp_path, preferred):
    """guard.sh with its preferred /usr/bin/claude-chrome replaced by PREFERRED,
    so the tests do not depend on what this host has installed."""
    text = open(GUARD).read()
    assert text.count(PREFERRED) == 2
    copy = tmp_path / "guard.sh"
    copy.write_text(text.replace(PREFERRED, str(preferred)))
    return copy


def expected(event):
    return f'sh "${{CLAUDE_PLUGIN_ROOT}}/hooks/guard.sh" {event}'


@pytest.mark.parametrize("tool", [
    "mcp__claude-in-chrome__navigate",
    "mcp__claude-in-chrome__select_browser",
    "mcp__claude-in-chrome__list_connected_browsers",
    "mcp__claude-in-chrome__browser_batch",
    "mcp__playwright__browser_navigate",
    "mcp__plugin_playwright_playwright__browser_click",
    "mcp__playwright-stealth__browser_snapshot",
])
def test_every_browser_tool_runs_the_guard_and_blocks_on_failure(tool):
    hooks = commands_for("PreToolUse", tool)
    assert len(hooks) == 1
    assert hooks[0]["type"] == "command"
    assert hooks[0]["command"] == expected("PreToolUse")
    assert hooks[0]["onFailure"] == "block"


@pytest.mark.parametrize("tool", ["Bash", "mcp__claude_ai_Gmail__get_thread", "mcp__easel__chart"])
def test_other_tools_not_guarded(tool):
    assert commands_for("PreToolUse", tool) == []


def test_select_result_and_session_start_reach_the_guard():
    assert [h["command"] for h in commands_for("PostToolUse", "mcp__claude-in-chrome__select_browser")] \
        == [expected("PostToolUse")]
    assert commands_for("PostToolUse", "mcp__claude-in-chrome__navigate") == []
    for source in ("startup", "resume", "fork"):
        assert [h["command"] for h in commands_for("SessionStart", source)] == [expected("SessionStart")]


def test_no_python_left_in_the_hooks():
    for entries in hooks_json().values():
        for entry in entries:
            for h in entry["hooks"]:
                assert "python" not in h["command"]
                assert "guard.sh" in h["command"]


@pytest.fixture
def stub(tmp_path):
    """A fake claude-chrome that records its arguments and stdin."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "log"
    script = bindir / "claude-chrome"
    script.write_text(f'#!/bin/sh\necho "$@" > "{log}.args"\n/bin/cat > "{log}.stdin"\n'
                      'echo \'{"from":"stub"}\'\nexit "${STUB_EXIT:-0}"\n')
    script.chmod(0o755)
    return bindir, log, guard_preferring(tmp_path, tmp_path / "nonexistent")


def test_runs_claude_chrome_guard_with_the_event(stub):
    bindir, log, guard = stub
    r = run("PreToolUse", {"PATH": str(bindir)}, guard=guard)
    assert r.returncode == 0
    assert r.stdout == '{"from":"stub"}\n'
    assert open(f"{log}.args").read() == "guard\n"
    assert json.loads(open(f"{log}.stdin").read())["session_id"] == SID


def test_guard_failure_keeps_its_exit_status(stub):
    """claude-chrome guard exits 1 on a bug; onFailure: block needs to see it."""
    bindir, _, guard = stub
    r = run("PreToolUse", {"PATH": str(bindir), "STUB_EXIT": "1"}, guard=guard)
    assert r.returncode == 1


def test_prefers_usr_bin_over_path(stub, tmp_path):
    bindir, log, _ = stub
    preferred = tmp_path / "preferred"
    preferred.write_text('#!/bin/sh\necho "{\\"from\\":\\"preferred $1\\"}"\n')
    preferred.chmod(0o755)
    r = run("PreToolUse", {"PATH": str(bindir)}, guard=guard_preferring(tmp_path, preferred))
    assert json.loads(r.stdout) == {"from": "preferred guard"}
    assert not os.path.exists(f"{log}.args")


def test_hint_is_safe_inside_json():
    hint = re.search(r"^hint='([^']*)'$", open(GUARD).read(), re.MULTILINE).group(1)
    assert '"' not in hint and "\\" not in hint
    assert INSTALL_URL in hint


@pytest.fixture
def no_binary(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    guard = guard_preferring(tmp_path, tmp_path / "nonexistent")
    return lambda event, **kw: run(event, {"PATH": str(empty)}, guard=guard, **kw)


def test_missing_binary_denies_with_install_hint(no_binary):
    r = no_binary("PreToolUse")
    assert r.returncode == 0
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "deny"
    assert INSTALL_URL in out["permissionDecisionReason"]
    assert "claude-profile" in out["permissionDecisionReason"]


def test_missing_binary_denies_playwright_too(no_binary):
    r = no_binary("PreToolUse", tool="mcp__playwright__browser_navigate")
    assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_missing_binary_tells_the_model_at_session_start(no_binary):
    r = no_binary("SessionStart")
    assert r.returncode == 0
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "SessionStart"
    assert INSTALL_URL in out["additionalContext"]


def test_missing_binary_after_select_is_a_visible_error(no_binary):
    r = no_binary("PostToolUse")
    assert r.returncode == 1
    assert INSTALL_URL in r.stderr
    assert r.stdout == ""


REAL = os.environ.get("CLAUDE_CHROME_TEST_BIN") or shutil.which("claude-chrome")


@pytest.fixture
def real(tmp_path):
    """The real binary on a fake, empty home: it touches no real grant."""
    if not REAL:
        pytest.skip("claude-chrome is not installed")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "claude-chrome").symlink_to(os.path.abspath(REAL))
    home = tmp_path / "home"
    runtime = tmp_path / "run"
    home.mkdir()
    runtime.mkdir(mode=0o700)
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(home), "XDG_RUNTIME_DIR": str(runtime),
           "XDG_CONFIG_HOME": str(home / ".config")}
    guard = guard_preferring(tmp_path, bindir / "claude-chrome")
    return lambda event: run(event, env, guard=guard)


def test_real_guard_denies_without_a_grant(real):
    r = real("PreToolUse")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert "claude-chrome start" in out["permissionDecisionReason"]


def test_real_guard_session_start(real):
    r = real("SessionStart")
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
