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
        # Nor read this machine's managed settings, or be told not to compact.
        self.managed = self.root / "managed-settings.json"
        patcher = mock.patch.object(statusline, "MANAGED_SETTINGS", self.managed)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("DISABLE_COMPACT", "DISABLE_AUTO_COMPACT"):
            os.environ.pop(name, None)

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


class ModelPartTest(unittest.TestCase):
    """The model, from the session JSON's model object: short, in its family's colour."""

    def part(self, **model):
        return statusline.model_part({"model": model})

    def test_short_names_in_family_colours(self):
        for model_id, shown in (
            ("claude-opus-5-5", "\033[38;5;183mo55\033[0m"),
            ("claude-fable-5-2", "\033[38;5;223mf52\033[0m"),
            ("claude-sonnet-5-5", "\033[38;5;157ms55\033[0m"),
            ("claude-haiku-5-5", "\033[38;5;117mh55\033[0m"),
            ("claude-mythos-6-0", "\033[38;5;222mm60\033[0m"),
        ):
            with self.subTest(model_id=model_id):
                self.assertEqual(self.part(id=model_id), shown)

    def test_suffixes_and_older_ids(self):
        for model_id, short in (
            ("claude-opus-5-5[1m]", "o55"),
            ("claude-sonnet-4-20250514", "s4"),
            ("claude-opus-4-1-20250805", "o41"),
            ("claude-3-5-sonnet-20241022", "s35"),
            ("us.anthropic.claude-opus-5-5-v1:0", "o55"),
            ("claude-opus-5-5@20260101", "o55"),
            ("CLAUDE-OPUS-5-5", "o55"),
            ("arn:aws:bedrock:us-east-2:123456789012:inference-profile/us.anthropic.claude-opus-5-5-v1:0", "o55"),
            ("bedrock/us-west-2/anthropic.claude-opus-5-5", "o55"),
            ("anthropic/claude-3.5-sonnet", "s35"),
        ):
            with self.subTest(model_id=model_id):
                self.assertEqual(statusline.model_short(model_id), (short, "opus" if "opus" in model_id.lower() else "sonnet"))

    def test_id_wins_over_display_name(self):
        self.assertEqual(self.part(id="claude-opus-5-5", display_name="Something"), "\033[38;5;183mo55\033[0m")

    def test_a_non_claude_id_is_not_hidden_by_a_claude_display_name(self):
        # tt-claude points Claude Code's opus/sonnet/haiku aliases at a Qwen.
        for display_name in ("Opus 5.5", "Opus", "Sonnet 5.5"):
            with self.subTest(display_name=display_name):
                self.assertEqual(self.part(id="qwen3.8-27b", display_name=display_name), "\033[37mqwen3.8-27b\033[0m")

    def test_display_name_when_the_id_does_not_parse(self):
        for model in ({"display_name": "Opus 5.5"}, {"id": "", "display_name": "Opus 5.5 (1M context)"},
                      {"id": None, "display_name": "Opus 5.5"}):
            with self.subTest(model=model):
                self.assertEqual(statusline.model_part({"model": model}), "\033[38;5;183mo55\033[0m")

    def test_unknown_claude_family_is_short_and_white(self):
        self.assertEqual(self.part(id="claude-zephyr-6-0"), "\033[37mz60\033[0m")

    def test_mythos_is_like_fable_but_not_the_same(self):
        self.assertNotEqual(statusline.MODEL_COLOURS["mythos"], statusline.MODEL_COLOURS["fable"])

    def test_other_models_are_shown_whole_in_white(self):
        # Not guessed at: tt-claude runs a Qwen, and `q38` would say nothing.
        for model, shown in (
            ({"id": "qwen3.8-27b", "display_name": "Qwen3.8-27B"}, "qwen3.8-27b"),
            ({"display_name": "Qwen3.8-27B"}, "Qwen3.8-27B"),
            ({"id": "gpt-4o"}, "gpt-4o"),
            ({"id": "llama-3-70b"}, "llama-3-70b"),
            ({"id": "llama-3-haiku-8b"}, "llama-3-haiku-8b"),
            ({"id": "opus-mt-en-de"}, "opus-mt-en-de"),
            ({"display_name": "Llama 3"}, "Llama 3"),
            ({"id": "claude-opus"}, "claude-opus"),
            ({"display_name": "Opus"}, "Opus"),
        ):
            with self.subTest(model=model):
                self.assertEqual(statusline.model_part({"model": model}), f"\033[37m{shown}\033[0m")

    def test_long_versions_are_cut(self):
        self.assertEqual(statusline.model_short("claude-opus-" + "5-" * 1000), ("o555", "opus"))

    def test_nothing_without_a_model(self):
        for session in (None, "x", [], {}, {"model": None}, {"model": "Opus"}, {"model": {}},
                        {"model": {"id": 5, "display_name": ["Opus"]}}, {"model": {"display_name": "  "}}):
            with self.subTest(session=session):
                self.assertEqual(statusline.model_part(session), "")

    def test_control_characters_are_dropped(self):
        self.assertEqual(self.part(display_name="Op\033[2Jus\n"), "\033[37mOp[2Jus\033[0m")

    def test_other_spaces_are_plain_spaces(self):
        # A no-break space is not isprintable(), but must not join the words.
        self.assertEqual(self.part(display_name="\u00a0Qwen\u00a03.8\u2003"), "\033[37mQwen 3.8\033[0m")
        self.assertEqual(self.part(display_name="Opus\u00a05.5"), "\033[38;5;183mo55\033[0m")

    def test_status_line_has_the_model_on_the_right_not_the_left(self):
        session = {"cwd": "/a", "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"}}
        with mock.patch.object(statusline, "account_part", return_value="(acct)"), mock.patch.dict(
            os.environ, {"COLUMNS": ""}
        ):
            self.assertEqual(
                statusline.status_line(session), "(acct) \033[01;34m/a\033[00m  \033[38;5;183mo55\033[0m"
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


NOW = 1_797_293_889
HOUR = 3600
DAY = 24 * HOUR
GREY, WHITE, YELLOW, RED, RESET = "\033[38;5;245m", "\033[37m", "\033[33m", "\033[31m", "\033[0m"
GREEN, CYAN = "\033[32m", "\033[36m"


def limits(**windows) -> dict:
    return {"rate_limits": windows}


class RemainingTimeTest(unittest.TestCase):
    def test_formats(self):
        for seconds, text in (
            (0, "<1m"),
            (59, "<1m"),
            (60, "1m"),
            (59 * 60 + 59, "59m"),
            (HOUR, "1h 0m"),
            (2 * HOUR + 14 * 60 + 30, "2h 14m"),
            (DAY - 1, "23h 59m"),
            (DAY, "1d 0h"),
            (4 * DAY + 9 * HOUR + 59 * 60, "4d 9h"),
        ):
            with self.subTest(seconds=seconds):
                self.assertEqual(statusline.format_remaining(seconds), text)


class WindowLabelTest(unittest.TestCase):
    def test_labels(self):
        for key, label in (
            ("five_hour", "5h"),
            ("seven_day", "7d"),
            ("seven_day_opus", "7d opus"),
            ("seven_day_oauth_apps", "7d oauth apps"),
            ("spend_limit", "spend"),
            ("monthly", "monthly"),
            ("x\033[2J_y", "x[2J y"),
        ):
            with self.subTest(key=key):
                self.assertEqual(statusline.window_label(key), label)

    def test_alone_the_week_needs_no_name(self):
        for key, label in (
            ("five_hour", "5h"),
            ("seven_day", ""),
            ("seven_day_opus", "opus"),
            ("spend_limit", "spend"),
            ("monthly", "monthly"),
        ):
            with self.subTest(key=key):
                self.assertEqual(statusline.window_label(key, alone=True), label)


class QuotaPartTest(unittest.TestCase):
    def part(self, session: object) -> str:
        return statusline.quota_part(session, NOW)

    def test_the_session_claude_code_sent(self):
        # Recorded from Claude Code 2.1.347 on 15 Dec 2026: seven_day only.
        session = limits(seven_day={"used_percentage": 12, "resets_at": 1_797_674_400})
        self.assertEqual(self.part(session), f"{WHITE}12% (4d 9h){RESET}")

    def test_five_hour_comes_first_then_seven_day_then_the_rest_by_name(self):
        session = limits(
            spend_limit={"used_percentage": 62.8, "resets_at": NOW + 10 * DAY, "used_usd": 314.12},
            seven_day_opus={"used_percentage": 50, "resets_at": NOW + 4 * DAY},
            seven_day={"used_percentage": 41.2, "resets_at": NOW + 3 * DAY},
            five_hour={"used_percentage": 23.5, "resets_at": NOW + 2 * HOUR + 14 * 60},
        )
        self.assertEqual(
            self.part(session),
            f"{WHITE}5h 24% (2h 14m){RESET} "
            f"{WHITE}7d 41% (3d 0h){RESET} "
            f"{WHITE}7d opus 50% (4d 0h){RESET} "
            f"{WHITE}spend 63% (10d 0h){RESET}",
        )

    def test_two_windows_are_both_named(self):
        session = limits(
            seven_day={"used_percentage": 12, "resets_at": NOW + 4 * DAY},
            five_hour={"used_percentage": 30, "resets_at": NOW + HOUR},
        )
        self.assertEqual(self.part(session), f"{WHITE}5h 30% (1h 0m){RESET} {WHITE}7d 12% (4d 0h){RESET}")

    def test_one_window_other_than_the_week_keeps_its_name(self):
        session = limits(five_hour={"used_percentage": 30, "resets_at": NOW + HOUR})
        self.assertEqual(self.part(session), f"{WHITE}5h 30% (1h 0m){RESET}")

    def test_only_windows_that_are_shown_count(self):
        # The five-hour window has reset and the spend limit has no percentage:
        # the week is the one window on the line, so it has no name.
        session = limits(
            five_hour={"used_percentage": 99, "resets_at": NOW},
            seven_day={"used_percentage": 12, "resets_at": NOW + 4 * DAY},
            spend_limit={"used_usd": 3},
        )
        self.assertEqual(self.part(session), f"{WHITE}12% (4d 0h){RESET}")

    def test_colour_warns_as_the_quota_runs_out(self):
        for used, colour in ((74, WHITE), (75, YELLOW), (89, YELLOW), (90, RED), (100, RED)):
            with self.subTest(used=used):
                session = limits(five_hour={"used_percentage": used, "resets_at": NOW + 60})
                expected = f"{WHITE}5h {used}% (1m){RESET}" if colour == WHITE else f"{colour}5h {used}%{RESET} {WHITE}(1m){RESET}"
                self.assertEqual(self.part(session), expected)

    def test_time_warns_as_the_week_runs_out(self):
        for seconds, text, colour in (
            (3 * DAY, "3d 0h", WHITE),
            (3 * DAY - 1, "2d 23h", YELLOW),
            (DAY, "1d 0h", YELLOW),
            (DAY - 1, "23h 59m", RED),
            (60, "1m", RED),
        ):
            with self.subTest(seconds=seconds):
                session = limits(seven_day={"used_percentage": 12, "resets_at": NOW + seconds})
                expected = f"{WHITE}12% ({text}){RESET}" if colour == WHITE else f"{WHITE}12%{RESET} {colour}({text}){RESET}"
                self.assertEqual(self.part(session), expected)

    def test_percentage_and_time_warn_apart(self):
        for used, seconds, expected in (
            (80, 4 * DAY, f"{YELLOW}80%{RESET} {WHITE}(4d 0h){RESET}"),
            (80, 2 * DAY, f"{YELLOW}80% (2d 0h){RESET}"),
            (95, 2 * DAY, f"{RED}95%{RESET} {YELLOW}(2d 0h){RESET}"),
            (95, HOUR, f"{RED}95% (1h 0m){RESET}"),
        ):
            with self.subTest(used=used, seconds=seconds):
                session = limits(seven_day={"used_percentage": used, "resets_at": NOW + seconds})
                self.assertEqual(self.part(session), expected)

    def test_a_per_model_week_warns_too(self):
        session = limits(seven_day_opus={"used_percentage": 12, "resets_at": NOW + 2 * DAY})
        self.assertEqual(self.part(session), f"{WHITE}opus 12%{RESET} {YELLOW}(2d 0h){RESET}")

    def test_only_the_week_s_time_warns(self):
        for key, label in (("five_hour", "5h"), ("spend_limit", "spend"), ("monthly", "monthly")):
            with self.subTest(key=key):
                session = limits(**{key: {"used_percentage": 12, "resets_at": NOW + HOUR}})
                self.assertEqual(self.part(session), f"{WHITE}{label} 12% (1h 0m){RESET}")

    def test_percentage_is_rounded_to_the_nearest(self):
        # As Claude Code's /usage shows it: 11.8% used is "12% used".
        for used, shown in ((11.8, 12), (0.4, 0), (0.5, 1), (99.4, 99), (99.6, 100), (130, 100), (-5, 0)):
            with self.subTest(used=used):
                session = limits(five_hour={"used_percentage": used, "resets_at": NOW + 60})
                self.assertIn(f"m5h {shown}%", self.part(session))

    def test_window_without_a_reset_time_shows_the_quota_alone(self):
        for window in ({"used_percentage": 12}, {"used_percentage": 12, "resets_at": "soon"}):
            with self.subTest(window=window):
                self.assertEqual(self.part(limits(seven_day=window)), f"{WHITE}12%{RESET}")

    def test_nothing_to_show(self):
        for session in (
            None,
            [],
            {},
            {"rate_limits": None},
            {"rate_limits": []},
            {"rate_limits": {}},
            limits(seven_day=None),
            limits(seven_day={}),
            limits(seven_day={"resets_at": NOW + DAY}),
            limits(seven_day={"used_percentage": "12"}),
            limits(seven_day={"used_percentage": True}),
            limits(seven_day={"used_percentage": float("nan")}),
            limits(seven_day={"used_percentage": 99, "resets_at": NOW}),
        ):
            with self.subTest(session=session):
                self.assertEqual(self.part(session), "")


class ContextPartTest(unittest.TestCase):
    def part(self, context: object) -> str:
        return statusline.context_part({"context_window": context})

    def test_the_session_claude_code_sent(self):
        # Recorded from Claude Code 2.1.347 on 15 Dec 2026.
        context = {
            "total_input_tokens": 183317,
            "total_output_tokens": 402,
            "context_window_size": 1000000,
            "current_usage": {
                "input_tokens": 2,
                "output_tokens": 402,
                "cache_creation_input_tokens": 1538,
                "cache_read_input_tokens": 181777,
            },
            "used_percentage": 46,
            "remaining_percentage": 54,
        }
        self.assertEqual(self.part(context), f"{GREY}ctx 46% (183k/{RESET}{CYAN}400k{RESET}{GREY}){RESET}")

    def test_limit_that_is_the_whole_window_is_green(self):
        for tokens, size, count, limit in ((460000, 1000000, "460k/", "1000k"), (92000, 200000, "92k/", "200k")):
            with self.subTest(size=size):
                context = {"used_percentage": 46, "context_window_size": size, "current_usage": {"input_tokens": tokens}}
                self.assertEqual(self.part(context), f"{GREY}ctx 46% ({count}{RESET}{GREEN}{limit}{RESET}{GREY}){RESET}")

    def test_limit_takes_no_colour_from_the_percentage(self):
        context = {"used_percentage": 92, "context_window_size": 1000000, "current_usage": {"input_tokens": 368000}}
        self.assertEqual(self.part(context), f"{RED}ctx 92% (368k/{RESET}{CYAN}400k{RESET}{RED}){RESET}")

    def test_limit_without_the_model_s_window_has_no_colour_of_its_own(self):
        for size in (None, 0, "1000000", True):
            with self.subTest(size=size):
                context = {"used_percentage": 46, "context_window_size": size, "current_usage": {"input_tokens": 183638}}
                self.assertEqual(self.part(context), f"{GREY}ctx 46% (184k/400k){RESET}")

    def test_no_limit_without_a_percentage_to_work_it_from(self):
        for used in (None, 0, "46"):
            with self.subTest(used=used):
                context = {"used_percentage": used, "context_window_size": 1000000, "current_usage": {"input_tokens": 5000}}
                shown = "ctx 0% (5k)" if used == 0 else "ctx (5k)"
                self.assertEqual(self.part(context), f"{GREY}{shown}{RESET}")

    def test_tokens_are_thousands_to_the_nearest(self):
        for tokens, shown in ((499, "(0k)"), (500, "(1k)"), (1499, "(1k/"), (183317, "(183k/"), (999500, "(1000k/")):
            with self.subTest(tokens=tokens):
                context = {"used_percentage": 46, "current_usage": {"input_tokens": tokens}}
                self.assertTrue(self.part(context).startswith(f"{GREY}ctx 46% {shown}"), self.part(context))

    def test_output_tokens_are_not_in_the_context(self):
        usage = {"input_tokens": 1000, "output_tokens": 50000, "cache_creation_input_tokens": 2000, "cache_read_input_tokens": 4000}
        self.assertEqual(self.part({"used_percentage": 46, "current_usage": usage}), f"{GREY}ctx 46% (7k/15k){RESET}")

    def test_tokens_take_the_percentage_s_colour(self):
        context = {"used_percentage": 92, "current_usage": {"input_tokens": 370000}}
        self.assertEqual(self.part(context), f"{RED}ctx 92% (370k/400k){RESET}")

    def test_all_zeros_is_no_count(self):
        # The statusline page: current_usage is "null or all zeros" after /compact.
        usage = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        self.assertEqual(self.part({"used_percentage": 12, "current_usage": usage}), f"{GREY}ctx 12%{RESET}")
        self.assertEqual(self.part({"current_usage": usage}), "")

    def test_limit_is_never_under_the_tokens_for_a_percentage_over_100(self):
        context = {"used_percentage": 150, "current_usage": {"input_tokens": 183638}}
        self.assertEqual(self.part(context), f"{RED}ctx 100% (184k/184k){RESET}")

    def test_no_limit_from_a_nearly_empty_context(self):
        for used, tokens, shown in ((1, 5134, "ctx 1% (5k)"), (9, 36000, "ctx 9% (36k)"), (9.9, 39600, "ctx 10% (40k)")):
            with self.subTest(used=used):
                context = {"used_percentage": used, "context_window_size": 1000000, "current_usage": {"input_tokens": tokens}}
                self.assertEqual(self.part(context), f"{GREY}{shown}{RESET}")
        context = {"used_percentage": 10, "context_window_size": 1000000, "current_usage": {"input_tokens": 40000}}
        self.assertEqual(self.part(context), f"{GREY}ctx 10% (40k/{RESET}{CYAN}400k{RESET}{GREY}){RESET}")

    def test_numbers_too_large_to_mean_anything_are_not_shown(self):
        for value in (1e300, 10**400, float("inf")):
            with self.subTest(value=value):
                self.assertEqual(self.part({"used_percentage": 46, "current_usage": {"input_tokens": value}}), f"{GREY}ctx 46%{RESET}")
                self.assertEqual(self.part({"used_percentage": value}), "")
                context = {"used_percentage": 46, "context_window_size": value, "current_usage": {"input_tokens": 183638}}
                self.assertEqual(self.part(context), f"{GREY}ctx 46% (184k/400k){RESET}")

    def test_either_alone(self):
        self.assertEqual(self.part({"current_usage": {"input_tokens": 5000}}), f"{GREY}ctx (5k){RESET}")
        for usage in (None, {}, [], {"input_tokens": "5000"}, {"input_tokens": True}, {"input_tokens": -5}, {"output_tokens": 5000}):
            with self.subTest(usage=usage):
                self.assertEqual(self.part({"used_percentage": 46, "current_usage": usage}), f"{GREY}ctx 46%{RESET}")

    def test_colour_warns_as_the_context_fills(self):
        for used, shown, colour in (
            (0, 0, GREY),
            (74.4, 74, GREY),
            (74.5, 75, YELLOW),
            (89.4, 89, YELLOW),
            (90, 90, RED),
            (100, 100, RED),
            (130, 100, RED),
            (-5, 0, GREY),
        ):
            with self.subTest(used=used):
                self.assertEqual(self.part({"used_percentage": used}), f"{colour}ctx {shown}%{RESET}")

    def test_nothing_to_show(self):
        # used_percentage is null until the session's first API response.
        for context in (None, [], {}, {"used_percentage": None}, {"used_percentage": "46"}, {"used_percentage": True}):
            with self.subTest(context=context):
                self.assertEqual(self.part(context), "")
        self.assertEqual(statusline.context_part(None), "")
        self.assertEqual(statusline.context_part({}), "")


class LimitInUseTest(unittest.TestCase):
    def test_limits(self):
        M = 1_000_000
        for tokens, used, size, limit in (
            # Recorded from Claude Code 2.1.347 on 15 Dec 2026: a 400k limit in a 1M window.
            (96299, 24, M, 400_000),
            (183317, 46, M, 400_000),
            (183638, 46, M, 400_000),
            (178000, 45, M, 400_000),
            (40000, 10, M, 400_000),
            # The whole window.
            (460000, 46, M, M),
            (995000, 99, M, M),
            (M, 100, M, M),
            (92000, 46, 200_000, 200_000),
            # Never over the model's window, even with numbers that say so.
            (150000, 50, 200_000, 200_000),
            (500000, 10, M, M),
            # Without the model's window.
            (183638, 46, None, 400_000),
            # No multiple of 100k fits: the next roundest.
            (69000, 46, M, 150_000),
            (59800, 46, M, 130_000),
            (58880, 46, M, 128_000),
        ):
            with self.subTest(tokens=tokens, used=used, size=size):
                self.assertEqual(statusline.limit_in_use(tokens, used, size), limit)

    def test_unknown(self):
        for tokens, used in ((0, 46), (183638, 0), (-5, 46), (183638, -1), (999, 46)):
            with self.subTest(tokens=tokens, used=used):
                self.assertIsNone(statusline.limit_in_use(tokens, used, 1_000_000))

    def test_unknown_while_the_context_is_nearly_empty(self):
        # A whole percent of little allows many limits: 5134 tokens at 1% of a
        # 1M window was worked out as 500k.
        self.assertEqual(statusline.LIMIT_MIN_USED, 10)
        for tokens, used in ((5134, 1), (4000, 1), (12000, 3), (36000, 9), (39600, 9.9)):
            with self.subTest(tokens=tokens, used=used):
                self.assertIsNone(statusline.limit_in_use(tokens, used, 1_000_000))

    def test_never_absurd(self):
        # Every limit and fill, the percentage rounded down or to the nearest.
        for limit, size in ((200_000, 200_000), (200_000, 1_000_000), (400_000, 1_000_000), (1_000_000, 1_000_000)):
            for tokens in range(1000, limit + 1, 997):
                for used in (tokens * 100 // limit, int(tokens * 100 / limit + 0.5)):
                    estimate = statusline.limit_in_use(tokens, used, size)
                    if used < statusline.LIMIT_MIN_USED:
                        self.assertIsNone(estimate, (limit, tokens, used))
                    else:
                        self.assertEqual(estimate, limit, (limit, size, tokens, used))


class CachePartTest(unittest.TestCase):
    def setUp(self):
        # The machine's own zone must not matter: pin one that is not Adelaide's.
        patcher = mock.patch.dict(os.environ, {"TZ": "UTC"})
        patcher.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(patcher.stop)

    def test_the_clock_is_the_tmux_status_line_s(self):
        # ~/.tmux.conf: #(TZ="Australia/Adelaide" date +"%I:%M%p")
        self.assertEqual((statusline.CLOCK_ZONE, statusline.CLOCK_FORMAT), ("Australia/Adelaide", "%I:%M%p"))

    def test_clock(self):
        for when, text in (
            (1_797_298_453, "12:04PM"),  # 15 Dec 2026 01:34:13 UTC, daylight time (+10:30)
            (1_797_298_453 + 9 * HOUR, "09:04PM"),
            (1_797_298_453 + 12 * HOUR, "12:04AM"),
            (1_782_000_000, "09:30AM"),  # 21 Jun 2026 00:00:00 UTC, standard time (+9:30)
        ):
            with self.subTest(when=when):
                self.assertEqual(statusline.clock(when), text)

    def test_clock_without_the_zone_is_the_machine_s(self):
        with mock.patch.object(statusline.zoneinfo, "ZoneInfo", side_effect=statusline.zoneinfo.ZoneInfoNotFoundError):
            self.assertEqual(statusline.clock(1_797_298_453), "01:34AM")

    def part(self, cache: object) -> str:
        return statusline.cache_part({"prompt_cache": cache}, NOW)

    def test_the_session_claude_code_sent(self):
        # Recorded from Claude Code 2.1.347 on 15 Dec 2026; 1797298453 is 01:34:13 UTC.
        cache = {"warm": True, "caching_observed": True, "ttl": "1h", "expires_at": 1_797_298_453, "requests": 50}
        self.assertEqual(self.part(cache), f"{GREY}cache 12:04PM{RESET}")

    def test_cold(self):
        for cache in (
            {"warm": False},
            {"warm": False, "expires_at": NOW + 60},
            {"warm": True, "expires_at": NOW},
            {"warm": True, "expires_at": NOW - 60},
        ):
            with self.subTest(cache=cache):
                self.assertEqual(self.part(cache), f"{YELLOW}cache cold{RESET}")

    def test_warm_without_an_expiry(self):
        for cache in ({"warm": True}, {"warm": True, "expires_at": None}, {"warm": True, "expires_at": "soon"}):
            with self.subTest(cache=cache):
                self.assertEqual(self.part(cache), f"{GREY}cache warm{RESET}")

    def test_nothing_to_show(self):
        for cache in (None, [], {}, {"expires_at": NOW + 60}, {"warm": "yes"}, {"warm": 1}):
            with self.subTest(cache=cache):
                self.assertEqual(self.part(cache), "")
        self.assertEqual(statusline.cache_part(None, NOW), "")


class CompactMarkTest(unittest.TestCase):
    """The parts with the mark: Claude Code compacts by itself."""

    def test_context(self):
        usage = {"input_tokens": 183638}
        for context, shown in (
            ({"used_percentage": 46}, f"{GREY}ctx\u21bb 46%{RESET}"),
            ({"current_usage": usage}, f"{GREY}ctx\u21bb (184k){RESET}"),
            ({"used_percentage": 46, "current_usage": usage}, f"{GREY}ctx\u21bb 46% (184k/400k){RESET}"),
            (
                {"used_percentage": 46, "current_usage": usage, "context_window_size": 1000000},
                f"{GREY}ctx\u21bb 46% (184k/{RESET}{CYAN}400k{RESET}{GREY}){RESET}",
            ),
            ({}, ""),
        ):
            with self.subTest(context=context):
                self.assertEqual(statusline.context_part({"context_window": context}, compacts=True), shown)

    def test_cache(self):
        for cache, shown in (
            ({"warm": True, "expires_at": NOW + 60}, f"{GREY}cache\u21bb {statusline.clock(NOW + 60)}{RESET}"),
            ({"warm": True}, f"{GREY}cache\u21bb warm{RESET}"),
            # Nothing is left to compact before: the cache has expired.
            ({"warm": False}, f"{YELLOW}cache cold{RESET}"),
            ({"warm": True, "expires_at": NOW}, f"{YELLOW}cache cold{RESET}"),
            ({}, ""),
        ):
            with self.subTest(cache=cache):
                self.assertEqual(statusline.cache_part({"prompt_cache": cache}, NOW, compacts=True), shown)

    def test_the_mark_is_one_column(self):
        self.assertEqual(statusline.COMPACT_MARK, "\u21bb")
        self.assertEqual(statusline.display_width(statusline.COMPACT_MARK), 1)


class CompactionSettingsTest(ProfileTestCase):
    """autoCompactEnabled and idleCompaction, read as Claude Code reads them."""

    def setUp(self):
        super().setUp()
        self.config_dir = self.root / "claude"
        self.project = self.root / "project"
        (self.project / ".claude").mkdir(parents=True)
        self.config_dir.mkdir()
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.config_dir)
        self.session = {"workspace": {"project_dir": str(self.project), "current_dir": str(self.project / "sub")}}
        self.files = {
            "managed": self.managed,
            "local": self.project / ".claude" / "settings.local.json",
            "project": self.project / ".claude" / "settings.json",
            "user": self.config_dir / "settings.json",
        }

    def write(self, where: str, value: object) -> None:
        self.files[where].write_text(value if isinstance(value, str) else json.dumps(value))

    def both(self):
        return statusline.auto_compact_on(self.session), statusline.idle_compaction_on(self.session)

    def test_managed_settings_are_claude_code_s(self):
        self.assertEqual(load_statusline().MANAGED_SETTINGS, pathlib.Path("/etc/claude-code/managed-settings.json"))

    def test_on_unless_set(self):
        self.assertEqual(self.both(), (True, True))
        self.write("user", {"model": "fable"})
        self.assertEqual(self.both(), (True, True))

    def test_each_file_can_switch_them_off(self):
        for where in self.files:
            with self.subTest(where=where):
                self.write(where, {"autoCompactEnabled": False, "idleCompaction": False})
                self.assertEqual(self.both(), (False, False))
                self.files[where].unlink()

    def test_each_is_its_own_setting(self):
        self.write("user", {"autoCompactEnabled": False})
        self.assertEqual(self.both(), (False, True))
        self.write("user", {"idleCompaction": False})
        self.assertEqual(self.both(), (True, False))

    def test_the_file_that_wins(self):
        order = ["managed", "local", "project", "user"]
        for index, winner in enumerate(order):
            with self.subTest(winner=winner):
                for where in order[index + 1 :]:
                    self.write(where, {"autoCompactEnabled": True, "idleCompaction": True})
                self.write(winner, {"autoCompactEnabled": False, "idleCompaction": False})
                self.assertEqual(self.both(), (False, False))
                for path in self.files.values():
                    path.unlink(missing_ok=True)

    def test_file_without_the_setting_does_not_decide(self):
        self.write("managed", {"env": {}})
        self.write("local", "not json")
        self.write("project", ["autoCompactEnabled"])
        self.write("user", {"autoCompactEnabled": False, "idleCompaction": "false"})
        self.assertEqual(self.both(), (False, True))

    def test_project_is_the_session_s_project_dir_then_its_cwd(self):
        self.write("project", {"autoCompactEnabled": False})
        self.assertFalse(statusline.auto_compact_on(self.session))
        self.assertFalse(statusline.auto_compact_on({"cwd": str(self.project)}))
        self.assertTrue(statusline.auto_compact_on({"cwd": str(self.project / "sub")}))

    def test_global_config_is_where_config_used_to_save_it(self):
        (self.config_dir / ".claude.json").write_text(json.dumps({"autoCompactEnabled": False, "idleCompaction": False}))
        self.assertEqual(self.both(), (False, True))
        self.write("user", {"autoCompactEnabled": True})
        self.assertEqual(self.both(), (True, True))

    def test_user_settings_without_a_config_dir_are_in_dot_claude(self):
        # Not beside ~/.claude.json, which is in the home directory itself.
        del os.environ["CLAUDE_CONFIG_DIR"]
        self.assertEqual(statusline.user_settings_file(), self.home / ".claude" / "settings.json")
        (self.home / "settings.json").write_text(json.dumps({"autoCompactEnabled": False, "idleCompaction": False}))
        self.assertEqual(self.both(), (True, True))
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "settings.json").write_text(json.dumps({"autoCompactEnabled": False, "idleCompaction": False}))
        self.assertEqual(self.both(), (False, False))

    def test_global_config_without_a_config_dir_is_in_home(self):
        del os.environ["CLAUDE_CONFIG_DIR"]
        (self.home / ".claude.json").write_text(json.dumps({"autoCompactEnabled": False}))
        self.assertEqual(self.both(), (False, True))

    def test_session_without_a_directory_has_no_project_settings(self):
        for session in ({"cwd": 5}, {"cwd": ["x"]}, {"workspace": {"project_dir": 5, "current_dir": None}}):
            with self.subTest(session=session), mock.patch.object(statusline.os, "getcwd", side_effect=OSError):
                self.assertEqual(statusline.settings_files(session), [self.managed, self.config_dir / "settings.json"])
                self.assertTrue(statusline.auto_compact_on(session))

    def test_file_that_is_not_a_small_regular_file_is_not_read(self):
        project = self.files["project"]
        off = json.dumps({"autoCompactEnabled": False})

        def fifo():
            os.mkfifo(project)

        def endless():
            project.symlink_to("/dev/zero")

        def directory():
            project.mkdir()

        def huge():
            project.write_text(off + " " * statusline.SETTINGS_MAX_BYTES)

        def deep():
            project.write_text("[" * 200_000 + "]" * 200_000)

        def not_utf8():
            project.write_bytes(b"\xff\xfe" + off.encode())

        for make in (fifo, endless, directory, huge, deep, not_utf8):
            with self.subTest(file=make.__name__):
                make()
                started = time.monotonic()
                self.assertTrue(statusline.auto_compact_on(self.session))
                self.assertLess(time.monotonic() - started, 1.0)
                if project.is_dir() and not project.is_symlink():
                    project.rmdir()
                else:
                    project.unlink()

    def test_symlink_to_a_settings_file_is_followed(self):
        target = self.root / "shared-settings.json"
        target.write_text(json.dumps({"autoCompactEnabled": False}))
        self.files["project"].symlink_to(target)
        self.assertFalse(statusline.auto_compact_on(self.session))

    def test_file_at_the_size_limit_is_read(self):
        body = json.dumps({"autoCompactEnabled": False})
        self.write("project", body + " " * (statusline.SETTINGS_MAX_BYTES - len(body)))
        self.assertFalse(statusline.auto_compact_on(self.session))

    def test_environment_switches_them_off(self):
        for name, value, expected in (
            ("DISABLE_AUTO_COMPACT", "1", (False, True)),
            ("DISABLE_AUTO_COMPACT", "true", (False, True)),
            ("DISABLE_AUTO_COMPACT", "0", (True, True)),
            ("DISABLE_AUTO_COMPACT", "", (True, True)),
            ("DISABLE_COMPACT", "1", (False, False)),
        ):
            with self.subTest(name=name, value=value), mock.patch.dict(os.environ, {name: value}):
                self.assertEqual(self.both(), expected)


class RightPartTest(unittest.TestCase):
    SESSION = {
        "context_window": {"used_percentage": 46},
        "prompt_cache": {"warm": False},
        **limits(seven_day={"used_percentage": 12, "resets_at": NOW + 4 * DAY}),
    }

    def setUp(self):
        # Not this machine's settings: no compaction, so no marks.
        for name in ("auto_compact_on", "idle_compaction_on"):
            patcher = mock.patch.object(statusline, name, return_value=False)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_settings_are_not_read_for_a_part_that_is_not_there(self):
        statusline.auto_compact_on.side_effect = AssertionError("read for nothing")
        statusline.idle_compaction_on.side_effect = AssertionError("read for nothing")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            right = statusline.right_part(limits(seven_day={"used_percentage": 12, "resets_at": NOW + 4 * DAY}), NOW)
        self.assertEqual((right, err.getvalue()), (f"{WHITE}12% (4d 0h){RESET}", ""))

    def test_marks_follow_the_settings(self):
        session = {"context_window": {"used_percentage": 46}, "prompt_cache": {"warm": True}}
        for auto, idle, shown in (
            (True, True, f"{GREY}ctx\u21bb 46%{RESET}  {GREY}cache\u21bb warm{RESET}"),
            (True, False, f"{GREY}ctx\u21bb 46%{RESET}  {GREY}cache warm{RESET}"),
            (False, True, f"{GREY}ctx 46%{RESET}  {GREY}cache\u21bb warm{RESET}"),
            (False, False, f"{GREY}ctx 46%{RESET}  {GREY}cache warm{RESET}"),
        ):
            with self.subTest(auto=auto, idle=idle):
                statusline.auto_compact_on.return_value = auto
                statusline.idle_compaction_on.return_value = idle
                self.assertEqual(statusline.right_part(session, NOW), shown)

    def test_a_bug_in_reading_a_setting_costs_only_its_part(self):
        statusline.auto_compact_on.side_effect = RuntimeError("boom")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            right = statusline.right_part(self.SESSION, NOW)
        self.assertEqual(right, f"{YELLOW}cache cold{RESET}  {WHITE}12% (4d 0h){RESET}")
        self.assertIn("RuntimeError: boom", err.getvalue())

    def test_context_then_cache_then_quota(self):
        self.assertEqual(
            statusline.right_part(self.SESSION, NOW),
            f"{GREY}ctx 46%{RESET}  {YELLOW}cache cold{RESET}  {WHITE}12% (4d 0h){RESET}",
        )

    def test_model_then_context_then_cache_then_quota(self):
        session = {"model": {"id": "claude-opus-5-5"}, **self.SESSION}
        self.assertEqual(
            statusline.right_part(session, NOW),
            f"\033[38;5;183mo55{RESET}  {GREY}ctx 46%{RESET}  {YELLOW}cache cold{RESET}  {WHITE}12% (4d 0h){RESET}",
        )

    def test_a_bug_in_the_model_costs_only_the_model(self):
        err = io.StringIO()
        with mock.patch.object(statusline, "model_part", side_effect=RuntimeError("boom")), contextlib.redirect_stderr(err):
            right = statusline.right_part(self.SESSION, NOW)
        self.assertEqual(right, f"{GREY}ctx 46%{RESET}  {YELLOW}cache cold{RESET}  {WHITE}12% (4d 0h){RESET}")
        self.assertIn("RuntimeError: boom", err.getvalue())

    def test_missing_parts_leave_no_gap(self):
        self.assertEqual(statusline.right_part({"context_window": {"used_percentage": 46}}, NOW), f"{GREY}ctx 46%{RESET}")
        self.assertEqual(statusline.right_part({}, NOW), "")

    def test_a_bug_in_one_part_costs_only_that_part(self):
        err = io.StringIO()
        with mock.patch.object(statusline, "cache_part", side_effect=RuntimeError("boom")), contextlib.redirect_stderr(err):
            right = statusline.right_part(self.SESSION, NOW)
        self.assertEqual(right, f"{GREY}ctx 46%{RESET}  {WHITE}12% (4d 0h){RESET}")
        self.assertIn("RuntimeError: boom", err.getvalue())


class HostileInputTest(unittest.TestCase):
    def test_session_that_cannot_be_parsed_is_no_session(self):
        for text in ("", "not json", "9" * 5000, "[" * 200_000 + "]" * 200_000):
            with self.subTest(text=text[:20]):
                self.assertIsNone(statusline.parse_session(text))

    def test_directory_name_cannot_carry_control_characters(self):
        self.assertEqual(statusline.cwd_part("/a/\033[31mred\n\r\033]0;t\x07/b"), "\033[01;34m/a/[31mred]0;t/b\033[00m")
        self.assertEqual(statusline.cwd_part("/home/tim/local"), "\033[01;34m/home/tim/local\033[00m")
        self.assertEqual(statusline.cwd_part("/日本/é"), "\033[01;34m/日本/é\033[00m")
        self.assertEqual(statusline.cwd_part(5), "\033[01;34m5\033[00m")

    def test_directory_name_keeps_everything_else(self):
        # A no-break space, an ideographic space, a joined emoji (U+200D), a
        # zero-width non-joiner and a private-use character are not printable
        # to Python, but they are the directory's name.
        for name in ("/a\u00a0b", "/c\u3000d", "/\U0001f468\u200d\U0001f469\u200d\U0001f467", "/\u0646\u200c\u0647", "/\ue0b0", "/a b/日本/e\u0301"):
            with self.subTest(name=name):
                self.assertEqual(statusline.cwd_part(name), f"\033[01;34m{name}\033[00m")

    def test_every_control_character_is_dropped(self):
        controls = "".join(chr(code) for code in (*range(0x20), *range(0x7F, 0xA0)))
        self.assertEqual(statusline.cwd_part(f"/a{controls}b"), "\033[01;34m/ab\033[00m")

    def test_is_number(self):
        for value in (0, 1, -1, 0.5, 1e15, 1_797_300_832_000):
            with self.subTest(value=value):
                self.assertTrue(statusline.is_number(value))
        for value in (True, False, None, "1", [1], float("nan"), float("inf"), -float("inf"), 1e16, 1e300, 10**400, -(10**400)):
            with self.subTest(value=value):
                self.assertFalse(statusline.is_number(value))

    def test_times_that_are_not_times_cost_only_their_part(self):
        for expires_at in (1_797_300_832_000, 1e15, -1e15):
            with self.subTest(expires_at=expires_at):
                session = {"prompt_cache": {"warm": True, "expires_at": expires_at}, **limits(seven_day={"used_percentage": 12})}
                err = io.StringIO()
                with mock.patch.object(statusline, "idle_compaction_on", return_value=False), contextlib.redirect_stderr(err):
                    right = statusline.right_part(session, NOW)
                self.assertTrue(right.endswith(f"{WHITE}12%{RESET}"), right)


class DisplayWidthTest(unittest.TestCase):
    def test_widths(self):
        for text, width in (
            ("", 0),
            ("abc", 3),
            ("\033[38;5;42m(a)\033[0m \033[01;34m/b\033[00m", 6),
            ("⌂a", 2),  # ⌂ is one cell
            ("日本", 4),
            ("é", 1),  # a combining accent takes no cell
        ):
            with self.subTest(text=text):
                self.assertEqual(statusline.display_width(text), width)


class LayoutTest(unittest.TestCase):
    def test_right_part_ends_at_the_margin(self):
        line = statusline.layout("left", "right", 40)
        self.assertEqual(line, "left" + " " * (40 - statusline.RIGHT_MARGIN - 9) + "right")
        self.assertEqual(statusline.display_width(line), 40 - statusline.RIGHT_MARGIN)

    def test_colour_codes_take_no_room(self):
        left, right = "\033[01;34mleft\033[00m", f"{GREY}right{RESET}"
        line = statusline.layout(left, right, 40)
        self.assertEqual(statusline.display_width(line), 40 - statusline.RIGHT_MARGIN)
        self.assertTrue(line.startswith(left) and line.endswith(right))

    def test_no_right_part_leaves_the_line_alone(self):
        self.assertEqual(statusline.layout("left", "", 40), "left")

    def test_unknown_width_puts_it_straight_after(self):
        self.assertEqual(statusline.layout("left", "right", None), "left  right")

    def test_too_narrow_puts_it_straight_after(self):
        exact = 4 + 2 + 5 + statusline.RIGHT_MARGIN
        self.assertEqual(statusline.layout("left", "right", exact), "left  right")
        self.assertEqual(statusline.layout("left", "right", exact - 1), "left  right")
        self.assertEqual(statusline.layout("left", "right", exact + 1), "left   right")


class TerminalColumnsTest(unittest.TestCase):
    def test_columns(self):
        for value, columns in (
            ("192", 192),
            (" 80 ", 80),
            ("", None),
            ("wide", None),
            ("0", None),
            ("-3", None),
            ("2000", 2000),
            # No terminal is this wide: padding out to it would take the line down.
            ("2001", None),
            ("99999999999999", None),
            ("9" * 5000, None),
        ):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"COLUMNS": value}):
                self.assertEqual(statusline.terminal_columns(), columns)

    def test_unset(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("COLUMNS", None)
            self.assertIsNone(statusline.terminal_columns())


class QuotaLineTest(ProfileTestCase):
    """main() puts the quota at the right of the line."""

    LINE = WindowNameTest.LINE
    run_main = WindowNameTest.run_main
    SESSION = json.dumps({"cwd": "/a", **limits(seven_day={"used_percentage": 12, "resets_at": NOW + 4 * DAY})})
    LEFT = LINE.rstrip("\n")
    RIGHT = f"{WHITE}12% (4d 0h){RESET}"

    def run_quota(self, columns: str | None):
        with mock.patch.dict(os.environ), mock.patch.object(statusline.time, "time", return_value=NOW):
            os.environ.pop("COLUMNS", None)
            if columns is not None:
                os.environ["COLUMNS"] = columns
            return self.run_main(self.SESSION, mock.Mock())

    def test_quota_is_right_aligned(self):
        status, out, err = self.run_quota("80")
        self.assertEqual((status, err), (0, ""))
        self.assertTrue(out.startswith(self.LEFT + "  "))
        self.assertTrue(out.endswith(self.RIGHT + "\n"))
        self.assertEqual(statusline.display_width(out.rstrip("\n")), 80 - statusline.RIGHT_MARGIN)

    def test_quota_without_a_width(self):
        status, out, err = self.run_quota(None)
        self.assertEqual((status, out, err), (0, f"{self.LEFT}  {self.RIGHT}\n", ""))

    def test_a_bug_in_the_quota_costs_only_the_quota(self):
        with mock.patch.object(statusline, "quota_part", side_effect=RuntimeError("boom")):
            status, out, err = self.run_quota("80")
        self.assertEqual((status, out), (0, self.LINE))
        self.assertIn("RuntimeError: boom", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
