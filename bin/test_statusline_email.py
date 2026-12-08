#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Tests for statusline-email.py.

    uv run --no-project bin/test_statusline_email.py

Temporary files go under the repository's .tmp/ (gitignored), never /tmp.
"""

import contextlib
import importlib.util
import io
import json
import os
import pathlib
import signal
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
TMP_ROOT = HERE.parent / ".tmp"


def load_statusline():
    spec = importlib.util.spec_from_file_location("statusline_email", HERE / "statusline-email.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


statusline = load_statusline()


class ReservedColourTest(unittest.TestCase):
    """Without claude-profile: a pinned account's colour, else the reserved one."""

    def setUp(self):
        # No claude-profile here: never run the real one or touch the real cache.
        patcher = mock.patch.object(statusline, "profile_colours", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_reserved_colour_is_claude_profiles(self):
        # claude-profile README, "Colours and Chromes", "Accounts without a
        # colour"; internal/colour/colour.go, ReservedXterm.
        self.assertEqual(statusline.RESERVED_COLOUR, 243)
        self.assertTrue(statusline.valid_xterm(statusline.RESERVED_COLOUR))

    def test_unconfigured_account_gets_the_reserved_colour(self):
        # The old rule hashed these onto 170, 220, 204 and 118.
        for email in ("me@example.com", "claude@example.com", "claude@example.org", "a@example.com"):
            with self.subTest(email=email):
                self.assertEqual(statusline.colour_for(email), 243)

    def test_two_unconfigured_accounts_get_the_same_colour(self):
        first = statusline.colour_for("me@example.com")
        second = statusline.colour_for("claude@example.org")
        self.assertEqual(first, second)
        self.assertEqual(first, statusline.RESERVED_COLOUR)

    def test_whole_status_line_for_an_unconfigured_account(self):
        self.assertEqual(statusline.coloured("me@example.com"), "\033[38;5;243m(me@example.com)\033[0m")

    def test_own_profile_shows_only_the_marked_account(self):
        for profile in ("me@example.com", "me-example-com", "Me-Example-Com"):
            with self.subTest(profile=profile):
                self.assertEqual(
                    statusline.coloured("me@example.com", profile), "\033[38;5;243m(\u2302me@example.com)\033[0m"
                )

    def test_another_profile_is_still_named(self):
        for profile in ("work", "default", "me-example", "other-example-com", "me-example-com-2"):
            with self.subTest(profile=profile):
                self.assertEqual(
                    statusline.coloured("me@example.com", profile),
                    f"\033[38;5;243m(me@example.com / {profile})\033[0m",
                )

    def test_own_profile_ignores_the_account_s_case(self):
        self.assertTrue(statusline.is_own_profile("Me@Example.com", "me-example-com"))
        self.assertFalse(statusline.is_own_profile("", ""))

    def test_pinned_wins_over_reserved(self):
        for email, xterm in statusline.PINNED_COLOURS.items():
            with self.subTest(email=email):
                self.assertEqual(statusline.colour_for(email.upper()), xterm)

    def test_no_pinned_account_has_the_reserved_colour(self):
        # claude-profile refuses a configured colour whose xterm is 243, so an
        # account shown in it is always one without a colour.
        self.assertNotIn(statusline.RESERVED_COLOUR, statusline.PINNED_COLOURS.values())

    def test_the_hash_and_the_palette_are_gone(self):
        for name in ("FALLBACK_COLOURS", "fallback_colour", "fnv1a_32"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(statusline, name))


PROFILE_LIST = {
    "accounts": ["me@example.com", "claude@example.com", "new@example.com"],
    "account_details": [
        {
            "email": "me@example.com",
            "color": {"light": "#1baf7a", "dark": "#00d787", "xterm": 35},
            "color_source": "config",
        },
        {
            "email": "Claude@Example.com",
            "color": {"light": "#a68a00", "dark": "#ffd700", "xterm": 220},
            "color_source": "config",
        },
        {
            # An account without a configured colour: the reserved colour.
            "email": "new@example.com",
            "color": {"light": "#767676", "dark": "#767676", "xterm": 243},
            "color_source": "fallback",
        },
    ],
    "profiles": [],
    "configs": [],
    "chromes": [],
}


class ProfileTestCase(unittest.TestCase):
    """A sandbox: fake claude-profile on PATH, own XDG dirs and HOME."""

    def setUp(self):
        TMP_ROOT.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix="test_statusline_")
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.bin = self.root / "bin"
        self.runtime = self.root / "runtime"
        self.config_home = self.root / "config"
        self.home = self.root / "home"
        for d in (self.bin, self.runtime, self.config_home / "claude-profile", self.home):
            d.mkdir(parents=True)
        self.config = self.config_home / "claude-profile" / "config.json"
        self.config.write_text("{}")
        self.calls = self.root / "calls"
        self.output = self.root / "output.json"
        env = {
            # Only the fake: the real claude-profile lives in /usr/bin.
            "PATH": str(self.bin),
            "XDG_RUNTIME_DIR": str(self.runtime),
            "XDG_CONFIG_HOME": str(self.config_home),
            "HOME": str(self.home),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("CLAUDE_PROFILE", None)
        # Run inside tmux, main() must not find the developer's window to name.
        os.environ.pop("TMUX", None)
        os.environ.pop("TMUX_PANE", None)

    def fake_profile(self, body: str = "", exit_code: int = 0, output=PROFILE_LIST):
        """Install a claude-profile that logs each call and prints self.output."""
        if output is not None:
            self.output.write_text(output if isinstance(output, str) else json.dumps(output))
        script = self.bin / "claude-profile"
        script.write_text(
            "#!/bin/sh\n"
            f'echo "$*" >> "{self.calls}"\n'
            f"{body}\n"
            f'[ -f "{self.output}" ] && /bin/cat "{self.output}"\n'
            f"exit {exit_code}\n"
        )
        script.chmod(0o755)

    def call_count(self) -> int:
        return len(self.calls.read_text().splitlines()) if self.calls.exists() else 0

    def cache(self) -> pathlib.Path:
        return self.runtime / statusline.CACHE_NAME


class ClaudeProfileColourTest(ProfileTestCase):
    def test_uses_xterm_from_account_details(self):
        self.fake_profile()
        self.assertEqual(statusline.colour_for("me@example.com"), 35)
        self.assertEqual(self.calls.read_text(), "list --json\n")

    def test_email_match_ignores_case_and_space(self):
        self.fake_profile()
        self.assertEqual(statusline.colour_for(" ME@example.com "), 35)
        self.assertEqual(statusline.colour_for("claude@example.com"), 220)

    def test_claude_profile_beats_reserved(self):
        # An account we would show in the reserved colour, given one in the config.
        self.fake_profile()
        self.assertNotEqual(statusline.colour_for("me@example.com"), statusline.RESERVED_COLOUR)

    def test_claude_profile_beats_pinned(self):
        pinned = next(iter(statusline.PINNED_COLOURS))
        listing = {"account_details": [{"email": pinned, "color": {"xterm": 99}}]}
        self.fake_profile(output=listing)
        self.assertEqual(statusline.colour_for(pinned), 99)

    def test_whole_status_line(self):
        self.fake_profile()
        claude_dir = self.root / "claude"
        claude_dir.mkdir()
        (claude_dir / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"emailAddress": "me@example.com"}})
        )
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(claude_dir)}), mock.patch(
            "sys.stdin", io.StringIO('{"workspace": {"current_dir": "/w"}}')
        ), contextlib.redirect_stdout(out):
            self.assertEqual(statusline.main(), 0)
        self.assertEqual(
            out.getvalue(), "\033[38;5;35m(me@example.com / claude)\033[0m \033[01;34m/w\033[00m\n"
        )


class ProfileNameTest(ProfileTestCase):
    """The profile shown beside the account."""

    def name(self, **env):
        with mock.patch.dict(os.environ, env):
            return statusline.profile_name()

    def test_no_config_dir_is_default(self):
        self.assertEqual(self.name(), "default")

    def test_dot_claude_is_default(self):
        self.assertEqual(self.name(CLAUDE_CONFIG_DIR=str(self.home / ".claude")), "default")
        self.assertEqual(self.name(CLAUDE_CONFIG_DIR=str(self.home / ".claude") + "/"), "default")

    def test_profile_directory(self):
        self.assertEqual(self.name(CLAUDE_CONFIG_DIR=str(self.home / ".claude-work")), "work")
        self.assertEqual(self.name(CLAUDE_CONFIG_DIR=str(self.home / ".claude-me-mith-ro") + "/"), "me-mith-ro")

    def test_other_directory_is_its_name(self):
        self.assertEqual(self.name(CLAUDE_CONFIG_DIR="/srv/elsewhere"), "elsewhere")

    def test_claude_profile_wins(self):
        self.assertEqual(
            self.name(CLAUDE_PROFILE="named", CLAUDE_CONFIG_DIR=str(self.home / ".claude-work")), "named"
        )

    def test_empty_claude_profile_is_ignored(self):
        self.assertEqual(self.name(CLAUDE_PROFILE=" ", CLAUDE_CONFIG_DIR=str(self.home / ".claude-work")), "work")

    def test_bare_prefix_is_unknown(self):
        self.assertEqual(self.name(CLAUDE_CONFIG_DIR=str(self.home / ".claude-")), statusline.UNKNOWN)

    def test_control_characters_are_dropped(self):
        self.assertEqual(self.name(CLAUDE_PROFILE="a\033[2Jb\n"), "a[2Jb")

    def test_account_part_names_the_profile(self):
        self.fake_profile()
        claude_dir = self.home / ".claude-work"
        claude_dir.mkdir()
        (claude_dir / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"emailAddress": "me@example.com"}})
        )
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(claude_dir)}):
            self.assertEqual(statusline.account_part(), "\033[38;5;35m(me@example.com / work)\033[0m")

    def test_unknown_account_still_names_the_profile(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.home / ".claude-work")}):
            self.assertEqual(statusline.account_part(), "(??? / work)")

    def test_coloured_without_a_profile_is_the_account_alone(self):
        self.fake_profile()
        self.assertEqual(statusline.coloured("me@example.com"), "\033[38;5;35m(me@example.com)\033[0m")


class WindowNameTest(ProfileTestCase):
    """main() hands the session to tmux_window_name, and survives whatever it does."""

    LINE = "(??? / default) \033[01;34m/a\033[00m\n"

    def run_main(self, stdin: str, module):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(sys.modules, {"tmux_window_name": module}), mock.patch(
            "sys.stdin", io.StringIO(stdin)
        ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = statusline.main()
        return status, out.getvalue(), err.getvalue()

    def test_sandbox_has_no_tmux(self):
        # Run inside tmux, no test may be able to reach the developer's real window.
        self.assertNotIn("TMUX", os.environ)
        self.assertNotIn("TMUX_PANE", os.environ)

    def test_main_passes_session_to_window_naming(self):
        module = mock.Mock()
        status, out, err = self.run_main('{"session_name": "x", "cwd": "/a"}', module)
        module.update.assert_called_once_with({"session_name": "x", "cwd": "/a"})
        self.assertEqual((status, out, err), (0, self.LINE, ""))

    def test_main_survives_window_naming_failure(self):
        module = mock.Mock()
        module.update.side_effect = RuntimeError("boom")
        status, out, err = self.run_main('{"cwd": "/a"}', module)
        self.assertEqual((status, out), (0, self.LINE))
        self.assertIn("RuntimeError: boom", err)

    def test_main_survives_missing_module(self):
        # None in sys.modules makes the import raise ModuleNotFoundError.
        status, out, err = self.run_main('{"cwd": "/a"}', None)
        self.assertEqual((status, out), (0, self.LINE))
        self.assertIn("ModuleNotFoundError", err)

    def test_main_bad_json_still_prints(self):
        module = mock.Mock()
        with mock.patch.object(statusline.os, "getcwd", return_value="/a"):
            status, out, err = self.run_main("not json", module)
        module.update.assert_called_once_with(None)
        self.assertEqual((status, out, err), (0, self.LINE, ""))

    def test_line_is_printed_before_the_window_is_named(self):
        module = mock.Mock()
        seen = []
        module.update.side_effect = lambda session: seen.append(sys.stdout.getvalue())
        self.run_main('{"cwd": "/a"}', module)
        self.assertEqual(seen, [self.LINE])


class FallbackPathTest(ProfileTestCase):
    """Each way claude-profile can let us down ends at PINNED_COLOURS, then the reserved colour."""

    def assert_falls_back(self):
        pinned, pinned_colour = next(iter(statusline.PINNED_COLOURS.items()))
        self.assertEqual(statusline.colour_for(pinned), pinned_colour)
        self.assertEqual(statusline.colour_for("me@example.com"), 243)
        self.assertEqual(statusline.colour_for("claude@example.org"), 243)

    def test_missing(self):
        self.assert_falls_back()
        self.assertEqual(json.loads(self.cache().read_text())["colours"], {})

    def test_non_zero_exit(self):
        self.fake_profile(exit_code=1)
        self.assert_falls_back()

    def test_bad_json(self):
        self.fake_profile(output="not json {")
        self.assert_falls_back()

    def test_wrong_shapes(self):
        for output in (
            [],
            {"account_details": "nope"},
            {"account_details": [None, {"email": "me@example.com"}]},
            {"account_details": [{"email": "me@example.com", "color": {"xterm": "35"}}]},
            {"account_details": [{"email": "me@example.com", "color": {"xterm": True}}]},
            {"account_details": [{"email": "me@example.com", "color": {"xterm": 300}}]},
            {"account_details": [{"email": "me@example.com", "color": {"xterm": 5}}]},
        ):
            with self.subTest(output=output):
                self.cache().unlink(missing_ok=True)
                self.fake_profile(output=output)
                self.assert_falls_back()

    def test_account_not_listed(self):
        self.fake_profile(output={"account_details": [{"email": "x@example.com", "color": {"xterm": 99}}]})
        self.assert_falls_back()

    def test_slow(self):
        # The sleep's child keeps the pipe open: killing just the shell would hang.
        self.fake_profile(body="/bin/sleep 5")
        start = time.monotonic()
        self.assert_falls_back()
        self.assertLess(time.monotonic() - start, 2.0)

    def test_escaped_child_holding_pipe(self):
        # A child in its own session survives the process-group kill and keeps
        # stdout open; we must not wait for it.
        pidfile = self.root / "escaped.pid"
        self.fake_profile(body=f'/usr/bin/setsid /bin/sleep 3 & echo $! > "{pidfile}"; /bin/sleep 3')
        self.addCleanup(self.kill_pid_in, pidfile)
        start = time.monotonic()
        self.assert_falls_back()
        self.assertLess(time.monotonic() - start, 2.0)

    def kill_pid_in(self, pidfile: pathlib.Path):
        with contextlib.suppress(OSError, ValueError):
            os.kill(int(pidfile.read_text()), signal.SIGKILL)

    def test_not_utf8_is_cached_as_failure(self):
        self.fake_profile(output=None)
        self.output.write_bytes(b'{"account_details": "\xff\xfe"}')
        self.assert_falls_back()
        self.assertEqual(json.loads(self.cache().read_text())["colours"], {})
        self.assertEqual(self.call_count(), 1)

    def test_internal_error_does_not_escape(self):
        with mock.patch.object(statusline, "profile_colours", side_effect=RuntimeError("bug")):
            self.assertEqual(statusline.colour_for("me@example.com"), 243)


class CacheTest(ProfileTestCase):
    def test_second_call_uses_cache(self):
        self.fake_profile()
        statusline.colour_for("me@example.com")
        self.assertEqual(statusline.colour_for("me@example.com"), 35)
        self.assertEqual(self.call_count(), 1)
        self.assertEqual(self.cache().stat().st_mode & 0o777, 0o600)

    def test_failure_is_cached_too(self):
        self.fake_profile(body="/bin/sleep 5")
        statusline.colour_for("me@example.com")
        start = time.monotonic()
        statusline.colour_for("me@example.com")
        self.assertLess(time.monotonic() - start, 0.2)
        self.assertEqual(self.call_count(), 1)

    def test_config_change_invalidates(self):
        self.fake_profile()
        statusline.colour_for("me@example.com")
        os.utime(self.config, ns=(0, self.config.stat().st_mtime_ns + 1_000_000_000))
        statusline.colour_for("me@example.com")
        self.assertEqual(self.call_count(), 2)

    def test_config_created_invalidates(self):
        self.config.unlink()
        self.fake_profile()
        statusline.colour_for("me@example.com")
        self.config.write_text("{}")
        statusline.colour_for("me@example.com")
        self.assertEqual(self.call_count(), 2)

    def test_expires_after_ttl(self):
        self.fake_profile()
        statusline.colour_for("me@example.com")
        later = time.time() + statusline.CACHE_TTL + 1
        with mock.patch.object(statusline.time, "time", return_value=later):
            statusline.colour_for("me@example.com")
        self.assertEqual(self.call_count(), 2)

    def test_corrupt_cache_is_ignored(self):
        self.fake_profile()
        for junk in ("", "garbage", "[]", '{"config_mtime": 1}'):
            with self.subTest(junk=junk):
                self.cache().write_text(junk)
                self.assertEqual(statusline.colour_for("me@example.com"), 35)

    def test_no_runtime_dir_still_works(self):
        self.fake_profile()
        with mock.patch.dict(os.environ):
            del os.environ["XDG_RUNTIME_DIR"]
            self.assertEqual(statusline.colour_for("me@example.com"), 35)
            self.assertEqual(statusline.colour_for("me@example.com"), 35)
        self.assertEqual(self.call_count(), 2)

    def test_unwritable_runtime_dir(self):
        self.fake_profile()
        self.runtime.chmod(0o500)
        self.addCleanup(self.runtime.chmod, 0o700)
        self.assertEqual(statusline.colour_for("me@example.com"), 35)
        self.assertEqual(list(self.runtime.iterdir()), [])

    def fresh_cache_text(self, colours) -> str:
        return json.dumps(
            {"config_mtime": self.config.stat().st_mtime_ns, "written": time.time(), "colours": colours}
        )

    def test_fresh_cache_is_used(self):
        # The baseline the hardening tests below depart from.
        self.fake_profile()
        self.cache().write_text(self.fresh_cache_text({"me@example.com": 99}))
        self.assertEqual(statusline.colour_for("me@example.com"), 99)
        self.assertEqual(self.call_count(), 0)

    def test_symlinked_cache_is_ignored(self):
        self.fake_profile()
        elsewhere = self.root / "elsewhere.json"
        elsewhere.write_text(self.fresh_cache_text({"me@example.com": 99}))
        self.cache().symlink_to(elsewhere)
        self.assertEqual(statusline.colour_for("me@example.com"), 35)
        self.assertEqual(self.call_count(), 1)

    def test_fifo_cache_does_not_block(self):
        self.fake_profile()
        os.mkfifo(self.cache())

        def hung(signum, frame):
            raise AssertionError("read_cache blocked on a FIFO")

        old = signal.signal(signal.SIGALRM, hung)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        signal.alarm(2)
        try:
            self.assertEqual(statusline.colour_for("me@example.com"), 35)
        finally:
            signal.alarm(0)

    def test_cache_owned_by_someone_else_is_ignored(self):
        self.fake_profile()
        self.cache().write_text(self.fresh_cache_text({"me@example.com": 99}))
        with mock.patch.object(statusline.os, "getuid", return_value=os.getuid() + 1):
            self.assertEqual(statusline.colour_for("me@example.com"), 35)
        self.assertEqual(self.call_count(), 1)

    def test_oversized_cache_is_ignored(self):
        self.fake_profile()
        text = self.fresh_cache_text({"me@example.com": 99})
        self.cache().write_text(text + " " * statusline.CACHE_MAX_BYTES)
        self.assertEqual(statusline.colour_for("me@example.com"), 35)
        self.assertEqual(self.call_count(), 1)

    def test_cached_colour_out_of_range_is_ignored(self):
        self.fake_profile()
        for bad in (5, 300, -1, True, "99"):
            with self.subTest(bad=bad):
                self.cache().write_text(self.fresh_cache_text({"me@example.com": bad}))
                self.assertEqual(statusline.colour_for("me@example.com"), 243)

    def temp_cache(self) -> pathlib.Path:
        return self.runtime / f".{statusline.CACHE_NAME}.{os.getpid()}"

    def test_write_does_not_follow_symlinked_temp(self):
        self.fake_profile()
        victim = self.root / "victim"
        victim.write_text("keep me")
        self.temp_cache().symlink_to(victim)
        self.assertEqual(statusline.colour_for("me@example.com"), 35)
        self.assertEqual(victim.read_text(), "keep me")
        self.assertTrue(self.temp_cache().is_symlink())
        self.assertFalse(self.cache().exists())

    def test_write_skips_when_temp_exists(self):
        self.fake_profile()
        self.temp_cache().write_text("someone else's")
        self.assertEqual(statusline.colour_for("me@example.com"), 35)
        self.assertEqual(self.temp_cache().read_text(), "someone else's")
        self.assertFalse(self.cache().exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
