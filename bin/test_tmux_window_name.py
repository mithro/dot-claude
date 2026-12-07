#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Tests for tmux_window_name.py.

    uv run --no-project bin/test_tmux_window_name.py

No test runs a real tmux or claude: subprocess is patched throughout.
Temporary files go under the repository's .tmp/ (gitignored), never /tmp.
"""

import contextlib
import importlib.util
import io
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
TMP_ROOT = HERE.parent / ".tmp"


def load_module():
    spec = importlib.util.spec_from_file_location("tmux_window_name", HERE / "tmux_window_name.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


twn = load_module()


class RulesTest(unittest.TestCase):
    def test_mechanical_name(self):
        cases = {
            "gsheets fix": "gsheets-fix",
            "  Fix:  DNS_link!! ": "fix-dns-link",
            "abc-ping-fix": "abc-ping-fix",  # 12 chars, 3 words
            "bit.ly fix": "bit-ly-fix",
            "abc-sheet-fix": None,  # 13 chars
            "a b c d": None,  # 4 words
            "g2n ping": "g2n-ping",
            "Run #2": "run-2",
            "ng-sw-lib-#19": None,  # 4 words
            # Letters a name cannot hold: the model's to shorten.
            "café fix": None,
            "АльфаРомео": None,
            "x² fit": None,
            "???": None,
            "": None,
        }
        for title, name in cases.items():
            with self.subTest(title=title):
                self.assertEqual(twn.mechanical_name(title), name)

    def test_valid_name(self):
        for good in ("net", "tt-vga-cap", "abc-ping-fix", "g2n-ping", "apt-503", "2024"):
            with self.subTest(good=good):
                self.assertTrue(twn.valid_name(good))
        for bad in (
            "",
            "Tmux-Org",
            "two words",
            "a-b-c-d",
            "-lead",
            "trail-",
            "a--b",
            "welland-color-printer",
            "✳x",
            "a\n",
            "x²",
            "f.o-bom",
            "bit_ly",
            "café",
            "альфа",
        ):
            with self.subTest(bad=bad):
                self.assertFalse(twn.valid_name(bad))

    def test_ownable(self):
        for name in ("bash", "zsh", "sh", "claude", "claude-resume", "✳old-name", "✳"):
            with self.subTest(name=name):
                self.assertTrue(twn.ownable(name))
        for name in ("tmux-org", "h", "bash2", "claude-names", ""):
            with self.subTest(name=name):
                self.assertFalse(twn.ownable(name))


LONG_TITLE = "Chrome extension to fix bit.ly links"


class FakeTmux:
    """Stands in for subprocess.run: one window, whose name tmux reports and sets."""

    def __init__(self, name="bash"):
        self.name = name  # None: the pane is gone
        self.error = None
        self.calls = []
        # The model, reached through `claude -p`.
        self.reply = "fix-bitly\n"
        self.replies = []  # When not empty: one per call, in order.
        self.model_error = None
        self.model_status = 0
        self.model_calls = []  # (argv, kwargs)
        self.on_model = None  # Called during each model call.

    def __call__(self, argv, **kwargs):
        if argv[0] == "claude":
            self.model_calls.append((list(argv), kwargs))
            if self.on_model is not None:
                self.on_model()
            if self.model_error is not None:
                raise self.model_error
            reply = self.replies.pop(0) if self.replies else self.reply
            return subprocess.CompletedProcess(argv, self.model_status, stdout=reply, stderr="")
        self.calls.append(list(argv))
        if self.error is not None:
            raise self.error
        if argv[0] != "tmux" or self.name is None:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="can't find pane")
        if argv[1] == "display-message":
            return subprocess.CompletedProcess(argv, 0, stdout=self.name + "\n", stderr="")
        if argv[1] == "rename-window":
            self.name = argv[-1]
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected tmux command: {argv}")

    def renames(self):
        return [call for call in self.calls if call[1] == "rename-window"]


class TmuxTestCase(unittest.TestCase):
    """A runtime directory of our own, a fake tmux, and no real processes."""

    def setUp(self):
        TMP_ROOT.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=TMP_ROOT)
        self.addCleanup(tmp.cleanup)
        self.runtime = pathlib.Path(tmp.name)
        self.claude_dir = self.runtime / "dot-claude"
        env = {
            "TMUX": "/x/main,2542,0",
            "TMUX_PANE": "%66",
            "XDG_RUNTIME_DIR": tmp.name,
            "CLAUDE_CONFIG_DIR": str(self.claude_dir),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        # No test depends on the abbreviations the repository ships.
        self.config = self.runtime / "tmux_window_name.json"
        patcher = mock.patch.object(twn, "CONFIG_FILE", self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmux = FakeTmux()
        patcher = mock.patch.object(twn.subprocess, "run", self.tmux)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(twn.subprocess, "Popen")
        self.popen = patcher.start()
        self.addCleanup(patcher.stop)


KNOWN = {r"fpgas\.online": "fo", r"wafer\.space": "ws", "tiny.?tapeout": "tt"}


class AbbreviateTest(unittest.TestCase):
    def test_abbreviate(self):
        cases = {
            "wafer.space rebase": ("ws rebase", ["ws"]),
            "Wafer.Space run stats": ("ws run stats", ["ws"]),
            "Tiny Tapeout boards at welland.fpgas.online": ("tt boards at welland.fo", ["fo", "tt"]),
            "buy.wafer.space and fpgas.online, wafer.space": ("buy.ws and fo, ws", ["fo", "ws"]),
            # Only whole words.
            "wafer.spaces": ("wafer.spaces", []),
            "notwafer.space": ("notwafer.space", []),
            "wafer_space": ("wafer_space", []),
            "waferXspace": ("waferXspace", []),  # An escaped dot is a dot.
            # The long form is a regular expression, matched in any case.
            "Tiny Tapeout VGA": ("tt VGA", ["tt"]),
            "TINYTAPEOUT demo, tiny-tapeout board": ("tt demo, tt board", ["tt"]),
            "tiny  tapeout": ("tiny  tapeout", []),  # `.?` is one character at most.
            "tinytapeouts": ("tinytapeouts", []),
            "nothing known here": ("nothing known here", []),
            "": ("", []),
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(twn.abbreviate(title, KNOWN), expected)

    def test_underscore_separates_words(self):
        # As it does in a name: `tiny_tapeout_demo` is three words.
        cases = {
            "tiny_tapeout_demo fix": "tt_demo fix",
            "tinytapeout_vga": "tt_vga",
            "tt_um wafer.space_gf180": "tt_um ws_gf180",
            "_wafer.space_": "_ws_",
            # A digit is part of the word.
            "tinytapeout8 bringup": "tinytapeout8 bringup",
            "8tinytapeout": "8tinytapeout",
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(twn.abbreviate(title, KNOWN)[0], expected)
        self.assertEqual(twn.mechanical_name(twn.abbreviate("tiny_tapeout_demo", KNOWN)[0]), "tt-demo")

    def test_pattern_that_matches_nothing_wide_does_not_hang(self):
        # Each of these can match between two characters without taking any.
        known = {"(?<=-)": "z", r"\B": "y", r"(?<=\.)|foo": "f", r"wafer\.space": "ws"}
        self.assertEqual(
            twn.abbreviate("dns - fix, a , b v1. foo wafer.space-", known),
            ("dns - fix, a , b v1. f ws-", ["f", "ws"]),
        )

    def test_output_limit(self):
        cases = {
            ("x" * 250 + " wafer.space", 200): ("x" * 200, []),
            ("wafer.space " * 50, 10): ("ws ws ws w", ["ws"]),
            ("abcdefgh wafer.space", 10): ("abcdefgh w", []),  # Cut through: not kept whole.
            ("abcdefg wafer.space", 10): ("abcdefg ws", ["ws"]),
            ("wafer.space and tinytapeout", 9): ("ws and tt", ["tt", "ws"]),
            ("wafer.space and tinytapeout", 8): ("ws and t", ["ws"]),
            ("no match here", 5): ("no ma", []),
        }
        for (title, limit), expected in cases.items():
            with self.subTest(title=title[:30], limit=limit):
                self.assertEqual(twn.abbreviate(title, KNOWN, limit), expected)

    def test_only_the_start_of_a_very_long_title_is_searched(self):
        title = "wafer.space " * 20000
        short, used = twn.abbreviate(title, KNOWN)
        done = twn.MAX_SCAN_CHARS // len("wafer.space ")
        self.assertEqual(used, ["ws"])
        self.assertTrue(short.startswith("ws " * done + "wafer.space "))
        self.assertEqual(short.count("wafer.space"), 20000 - done)

    def test_first_listed_wins(self):
        known = {"big-storage": "bs", "big": "b"}
        self.assertEqual(twn.abbreviate("big-storage fan, big fan", known), ("bs fan, b fan", ["b", "bs"]))

    def test_unescaped_dot_is_any_character(self):
        self.assertEqual(twn.abbreviate("fpgas-online mcp", {"fpgas.online": "fo"}), ("fo mcp", ["fo"]))

    def test_patterns_do_not_see_each_others_output(self):
        known = {"wafer.space": "ws", "ws": "nope"}
        self.assertEqual(twn.abbreviate("wafer.space", known), ("ws", ["ws"]))

    def test_groups_in_a_pattern_are_its_own_business(self):
        known = {"(tiny)[ -]?(tapeout)": "tt", r"(?P<site>wafer)\.space": "ws"}
        self.assertEqual(twn.abbreviate("Tiny-Tapeout at wafer.space", known), ("tt at ws", ["tt", "ws"]))

    def test_no_abbreviations(self):
        self.assertEqual(twn.abbreviate("wafer.space rebase", {}), ("wafer.space rebase", []))

    def test_shipped_config(self):
        known = twn.load_abbreviations()
        self.assertEqual(twn.abbreviate("wafer.space, fpgas-online", known), ("ws, fo", ["fo", "ws"]))
        for title in (
            "tinytapeouts, Tiny Tapeouts",
            "fpgas online, fpgasonline",
            "Wafer Space, waferspace",
            "wafer.spaces, FPGAs.Onlines",
        ):
            with self.subTest(title=title):
                short, used = twn.abbreviate(title, known)
                self.assertEqual(len(used), 1 if "FPGAs" not in title else 2)
                self.assertRegex(short, r"^(tt|fo|ws), (tt|fo|ws)$")
        boards = {
            "Raspberry Pi boot fix": "rpi boot fix",
            "raspberrypi and RASPBERRY-PI": "rpi and rpi",
            "two Raspberry Pis, one Orange Pi": "two rpi, one opi",
            "orangepi_zero bringup": "opi_zero bringup",
            "raspberry pie recipe": "raspberry pie recipe",
            "rpi networking": "rpi networking",
            "crowdsupply die count": "cs die count",
            "Crowd Supply and CROWD-SUPPLY": "cs and cs",
            "crowdsupplying": "crowdsupplying",
            "Chrome extension to fix bit.ly links": "cr extension to fix bit.ly links",
            "Dedicated Chrome profile, chrome_tabs": "Dedicated cr profile, cr_tabs",
            "chromeext skill and chromium": "chromeext skill and chromium",
            "GitHub Actions cache, github.com": "gha cache, gh.com",
            "github_action runner, GitHub CLI": "gha runner, gh CLI",
            "githubs and github3": "githubs and github3",
            "Google Sheets layout, google_drive": "gsheets layout, gdrive",
            "googlesheet import, Google Docs": "gsheets import, gdocs",
            "Google Doc, google-slides, Google Slide": "gdocs, gslides, gslides",
            "Google Forms export, googleform": "gforms export, gforms",
            "Google Cloud, google docstring": "gg Cloud, gg docstring",
            "Google Drawings export, googledrawing": "gdraw export, gdraw",
            "Google Calendar sync, google calendars": "gcal sync, gcal",
            "google calender, Google Calandar, googlecalander": "gcal, gcal, gcal",
            "Google Meet link, google_chat bot": "gmeet link, gchat bot",
            "Google meeting, google chatter": "gg meeting, gg chatter",
            "googled it, googleapis": "googled it, googleapis",
            "Microsoft Teams, microsofts": "ms Teams, microsofts",
            "GlobalFoundries PDK, global foundries": "gf PDK, gf",
            "SkyWater 130, sky-water, skywaters": "sky 130, sky, skywaters",
        }
        for title, expected in boards.items():
            with self.subTest(title=title):
                self.assertEqual(twn.abbreviate(title, known)[0], expected)
        self.assertEqual(twn.mechanical_name(twn.abbreviate("Raspberry Pi boot fix", known)[0]), "rpi-boot-fix")
        # Still whole words, and one separator at most.
        self.assertEqual(twn.abbreviate("wafer  space, tinytapeoutss", known)[1], [])
        self.assertEqual(
            twn.abbreviate("Tiny Tapeout boards at tinytapeout.fpgas.online", known),
            ("tt boards at tt.fo", ["fo", "tt"]),
        )
        self.assertEqual(
            twn.abbreviate("TINY-TAPEOUT and Tiny_Tapeout", known),
            ("tt and tt", ["tt"]),
        )
        self.assertEqual(twn.mechanical_name(twn.abbreviate("Tiny Tapeout VGA", known)[0]), "tt-vga")


class ConfigTest(TmuxTestCase):
    def load(self, content):
        self.config.write_text(content)
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            return twn.load_abbreviations(), stderr.getvalue()

    def test_missing_file_is_no_abbreviations(self):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(twn.load_abbreviations(), {})
        self.assertEqual(stderr.getvalue(), "")

    def test_loads_patterns_as_written(self):
        known, complaint = self.load('{"abbreviations": {"Wafer\\\\.Space": "ws", "tiny.?tapeout": "tt"}}')
        self.assertEqual(known, {r"Wafer\.Space": "ws", "tiny.?tapeout": "tt"})
        self.assertEqual(complaint, "")
        self.assertEqual(twn.abbreviate("wafer.space", known), ("ws", ["ws"]))

    def test_unusable_patterns_are_left_out_and_named(self):
        content = (
            '{"abbreviations": {"wafer.space": "ws", "tiny(tapeout": "tt", "x*": "x", '
            '"(b)\\\\1": "bee", "a)|(?:b": "z"}}'
        )
        known, complaint = self.load(content)
        self.assertEqual(known, {"wafer.space": "ws", r"(b)\1": "bee"})
        # `a)|(?:b` would close the group the pattern is put in, and compile.
        for pattern in ("'tiny(tapeout'", "'x*'", "'a)|(?:b'"):
            self.assertIn(pattern, complaint)
        self.assertIn("matches the empty string", complaint)
        # A pattern's own groups and back-references work whatever else is listed.
        self.assertEqual(twn.abbreviate("wafer.space and bb", known), ("ws and bee", ["bee", "ws"]))

    def test_unusable_file_is_no_abbreviations_and_says_so(self):
        for content in ("{not json", "[]", '{"abbreviations": ["ws"]}', '"ws"'):
            with self.subTest(content=content):
                known, complaint = self.load(content)
                self.assertEqual(known, {})
                self.assertIn("tmux_window_name.json", complaint)

    def test_file_nested_too_deep_to_parse_is_no_abbreviations(self):
        known, complaint = self.load("[" * 200000)
        self.assertEqual(known, {})
        self.assertIn("tmux_window_name.json", complaint)

    def test_no_abbreviations_key_is_fine(self):
        self.assertEqual(self.load("{}"), ({}, ""))

    def test_unusable_entries_are_left_out_and_named(self):
        # A short form goes into window names: it has to be made of what a name is made of.
        content = (
            '{"abbreviations": {"wafer.space": "ws", "a": "W S", "b": "", "c": 5, "d": "x.y", '
            '"e": "-x", "": "z", "  ": "y", "big-storage": "big-st"}}'
        )
        known, complaint = self.load(content)
        self.assertEqual(known, {"wafer.space": "ws", "big-storage": "big-st"})
        for key in ("'a'", "'b'", "'c'", "'d'", "'e'"):
            self.assertIn(key, complaint)


class PaneKeyTest(TmuxTestCase):
    def test_pane_key(self):
        self.assertEqual(twn.pane_key(), "2542-66")

    def test_pane_key_needs_both_variables(self):
        for name, value in (("TMUX_PANE", None), ("TMUX", None), ("TMUX", "junk"), ("TMUX_PANE", "66")):
            with self.subTest(name=name, value=value), mock.patch.dict(os.environ):
                if value is None:
                    del os.environ[name]
                else:
                    os.environ[name] = value
                self.assertIsNone(twn.pane_key())


class UpdateTest(TmuxTestCase):
    def test_short_title_renames(self):
        twn.update({"session_name": "gsheets fix"})
        self.assertEqual(self.tmux.renames(), [["tmux", "rename-window", "-t", "%66", "✳gsheets-fix"]])
        self.popen.assert_not_called()

    def test_known_abbreviation_makes_a_title_fit(self):
        self.config.write_text('{"abbreviations": {"wafer.space": "ws"}}')
        twn.update({"session_name": "wafer.space rebase"})
        self.assertEqual(self.tmux.name, "✳ws-rebase")
        self.popen.assert_not_called()
        self.assertEqual(twn.read_title("2542-66"), "wafer.space rebase")  # As Claude Code sends it.

    def test_abbreviation_failure_names_from_the_title_as_it_is(self):
        # Whatever is wrong with the config, it is reported once per title, not per refresh.
        with mock.patch.object(twn, "abbreviate", side_effect=RuntimeError("boom")), contextlib.redirect_stderr(
            io.StringIO()
        ) as stderr:
            twn.update({"session_name": "gsheets fix"})
            twn.update({"session_name": "gsheets fix"})
        self.assertEqual(self.tmux.name, "✳gsheets-fix")
        self.assertEqual(stderr.getvalue().count("boom"), 1)

    def test_unchanged_title_does_not_read_the_config(self):
        twn.update({"session_name": "gsheets fix"})
        with mock.patch.object(twn, "load_abbreviations", side_effect=AssertionError("read")):
            twn.update({"session_name": "gsheets fix"})

    def test_unchanged_title_runs_nothing(self):
        twn.update({"session_name": "gsheets fix"})
        calls = len(self.tmux.calls)
        twn.update({"session_name": "gsheets fix"})
        self.assertEqual(len(self.tmux.calls), calls)
        self.popen.assert_not_called()

    def test_follows_a_rename(self):
        twn.update({"session_name": "gsheets fix"})
        twn.update({"session_name": "gmail zen"})
        self.assertEqual(self.tmux.name, "✳gmail-zen")

    def test_leaves_manual_name(self):
        self.tmux.name = "tmux-org"
        twn.update({"session_name": "gsheets fix"})
        self.assertEqual(self.tmux.renames(), [])
        calls = len(self.tmux.calls)
        twn.update({"session_name": "gsheets fix"})
        self.assertEqual(len(self.tmux.calls), calls)

    def test_same_name_is_not_set_again(self):
        self.tmux.name = "✳gsheets-fix"
        twn.update({"session_name": "gsheets fix"})
        self.assertEqual(self.tmux.renames(), [])

    def test_long_title_starts_worker_only(self):
        twn.update({"session_name": LONG_TITLE})
        self.assertEqual(self.tmux.renames(), [])
        self.popen.assert_called_once()
        argv = self.popen.call_args.args[0]
        self.assertEqual(argv[1], twn.__file__)
        # The title is not an argument: it may hold a NUL or be longer than an argv can be.
        self.assertEqual(argv[2:], ["--worker", "2542-66", "%66"])
        self.assertTrue(self.popen.call_args.kwargs["start_new_session"])

    def test_title_with_other_letters_goes_to_the_model(self):
        twn.update({"session_name": "café fix"})
        self.assertEqual(self.tmux.renames(), [])
        self.popen.assert_called_once()

    def test_long_title_starts_one_worker(self):
        twn.update({"session_name": LONG_TITLE})
        twn.update({"session_name": LONG_TITLE})
        self.popen.assert_called_once()

    def test_long_title_manual_window_no_worker(self):
        self.tmux.name = "tmux-org"
        twn.update({"session_name": LONG_TITLE})
        self.popen.assert_not_called()
        self.assertEqual(self.tmux.renames(), [])

    def test_ignores_unusable_input(self):
        for session in (None, "x", {}, {"session_name": ""}, {"session_name": 5}, {"session_name": "???"}, {"session_name": "..."}):
            with self.subTest(session=session):
                twn.update(session)
        self.assertEqual(self.tmux.renames(), [])
        self.popen.assert_not_called()

    def test_outside_tmux_does_nothing(self):
        with mock.patch.dict(os.environ):
            del os.environ["TMUX_PANE"]
            twn.update({"session_name": "gsheets fix"})
        self.assertEqual(self.tmux.calls, [])

    def test_without_runtime_dir_does_nothing(self):
        with mock.patch.dict(os.environ):
            del os.environ["XDG_RUNTIME_DIR"]
            twn.update({"session_name": "gsheets fix"})
        self.assertEqual(self.tmux.calls, [])

    def test_state_dir_is_private(self):
        twn.update({"session_name": "gsheets fix"})
        state = self.runtime / "claude-tmux-window-name"
        self.assertEqual(state.stat().st_mode & 0o777, 0o700)
        self.assertEqual((state / "2542-66.title").read_text(), "gsheets fix")

    def test_unwritable_state_starts_no_worker(self):
        # A full runtime directory must not become a model call on every refresh.
        with mock.patch.object(twn.os, "replace", side_effect=OSError(28, "No space left on device")):
            for _ in range(3):
                with self.assertRaises(OSError):
                    twn.update({"session_name": LONG_TITLE})
        self.popen.assert_not_called()
        self.assertEqual(self.tmux.renames(), [])
        state = self.runtime / "claude-tmux-window-name"
        self.assertEqual([path.name for path in state.iterdir()], [])

    def test_title_that_is_not_valid_unicode_is_ignored(self):
        # json.loads accepts a lone surrogate; no file, pipe or argv can carry one.
        for title in ("broken \ud800 title that is far too long to fit", "ok \udfff"):
            with self.subTest(title=title):
                twn.update({"session_name": title})
        self.assertEqual(self.tmux.calls, [])
        self.popen.assert_not_called()

    def test_title_with_carriage_return_is_handled_once(self):
        # Text-mode files turn \r into \n on the way back in: the title would
        # never compare as unchanged, and every refresh would start a worker.
        titles = (
            "A long title with a carriage\rreturn inside it",
            "another long title\r\nthat needs the model to name it",
            "one more long title\nwith a plain newline in the middle",
            "short\rcr",
            "nul \x00 in a title far too long to be a name",
        )
        for title in titles:
            with self.subTest(title=title):
                twn.update({"session_name": title})
                self.assertEqual(twn.read_title("2542-66"), title)
                calls, workers = len(self.tmux.calls), self.popen.call_count
                twn.update({"session_name": title})
                self.assertEqual(len(self.tmux.calls), calls)
                self.assertEqual(self.popen.call_count, workers)
        self.assertEqual(self.popen.call_count, 4)

    def test_cancelled_rename_is_tried_again(self):
        # Claude Code cancels a status line command the next refresh overtakes.
        self.tmux.error = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            twn.update({"session_name": "gsheets fix"})
        self.tmux.error = None
        twn.update({"session_name": "gsheets fix"})
        self.assertEqual(self.tmux.name, "✳gsheets-fix")

    def test_tmux_failure_renames_nothing(self):
        errors = (
            subprocess.TimeoutExpired(["tmux"], 1.0),
            FileNotFoundError("tmux"),
        )
        for error in errors:
            with self.subTest(error=error):
                self.tmux.error = error
                self.assertIsNone(twn.window_name("%66"))
                twn.update({"session_name": f"title {type(error).__name__}"})
        self.tmux.error = None
        self.tmux.name = None  # tmux runs, but the pane is gone
        self.assertIsNone(twn.window_name("%66"))
        twn.update({"session_name": "pane gone"})
        self.assertEqual(self.tmux.renames(), [])
        self.popen.assert_not_called()


class CleanReplyTest(unittest.TestCase):
    def test_clean_reply(self):
        cases = {
            "fix-bitly\n": "fix-bitly",
            "`poe-mech`": "poe-mech",
            '"net"': "net",
            "'net'\n": "net",
            "✳tt-vga": "tt-vga",
            "welland-color-printer": None,
            # The model sometimes corrects itself: its last line is its answer.
            "claude-gsheets-rename\n\nWait, that's over 10 characters. Shortening:\n\ngs-rename\n": "gs-rename",
            "gs-rename\n\nThat is 9 characters.": None,
            "Fix-Bitly": None,
            "z2m-mqtt": "z2m-mqtt",
            "bit.ly": None,
            "café": None,
            "": None,
        }
        for reply, name in cases.items():
            with self.subTest(reply=reply):
                self.assertEqual(twn.clean_reply(reply), name)

    def test_prompt_asks_for_the_target_not_the_limit(self):
        # The model overshoots by a character or two, so it is told TARGET_CHARS
        # and its reply is held to MAX_CHARS.
        self.assertIn("10 characters at most", twn.PROMPT)
        self.assertIn("over 10", twn.PROMPT)
        self.assertNotIn("12", twn.PROMPT)

    def test_prompt_names_the_characters(self):
        self.assertIn("only the letters a-z and digits", twn.PROMPT)

    def test_prompt_examples_are_names_it_may_return(self):
        examples = twn.PROMPT.split("Examples of good names: ")[1].split(".\n")[0].split(", ")
        self.assertGreater(len(examples), 5)
        for example in examples:
            with self.subTest(example=example):
                self.assertTrue(twn.valid_name(example))
                self.assertLessEqual(len(example), twn.TARGET_CHARS)


class AskModelTest(TmuxTestCase):
    def test_sends_title_on_stdin(self):
        title = "--help me"
        self.assertEqual(twn.ask_model(title), "fix-bitly\n")
        ((argv, kwargs),) = self.tmux.model_calls
        self.assertNotIn(title, argv)
        self.assertEqual(kwargs["input"], title)
        self.assertEqual(kwargs["timeout"], twn.MODEL_TIMEOUT)
        self.assertEqual(argv[:2], ["claude", "-p"])
        self.assertIn("--safe-mode", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--system-prompt") + 1], twn.PROMPT)

    def test_failures_return_none(self):
        for error in (subprocess.TimeoutExpired(["claude"], 60.0), FileNotFoundError("claude")):
            with self.subTest(error=error):
                self.tmux.model_error = error
                self.assertIsNone(twn.ask_model("a title"))
        self.tmux.model_error = None
        self.tmux.model_status = 1
        self.assertIsNone(twn.ask_model("a title"))


class WorkerTest(TmuxTestCase):
    KEY = "2542-66"

    def setUp(self):
        super().setUp()
        twn.write_title(self.KEY, LONG_TITLE)

    def worker(self):
        return twn.worker(self.KEY, "%66")

    def test_applies_model_name(self):
        self.assertEqual(self.worker(), 0)
        self.assertEqual(self.tmux.name, "✳fix-bitly")

    def test_uses_cache(self):
        self.worker()
        self.tmux.name = "bash"
        self.worker()
        self.assertEqual(len(self.tmux.model_calls), 1)
        self.assertEqual(self.tmux.name, "✳fix-bitly")

    def test_names_are_cached_in_the_claude_directory(self):
        self.worker()
        cache = self.claude_dir / "cache" / "tmux-window-name"
        (entry,) = cache.iterdir()
        self.assertTrue(entry.name.startswith("name-"))
        self.assertEqual(entry.read_text(), "fix-bitly")
        state = self.runtime / "claude-tmux-window-name"
        self.assertEqual([path.name for path in state.iterdir()], ["2542-66.title"])

    def test_claude_directory_defaults_to_home(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.runtime / "home")}):
            del os.environ["CLAUDE_CONFIG_DIR"]
            self.assertEqual(
                twn.cache_dir(), self.runtime / "home" / ".claude" / "cache" / "tmux-window-name"
            )

    def test_cache_that_cannot_be_made_is_no_cache(self):
        self.claude_dir.write_text("a file where the directory should be")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.worker(), 0)
        self.assertEqual(self.tmux.name, "✳fix-bitly")

    def test_rejected_reply_leaves_window_and_is_cached(self):
        self.tmux.reply = "welland-color-printer\n"
        self.assertEqual(self.worker(), 0)
        self.assertEqual(self.worker(), 0)
        self.assertEqual(self.tmux.renames(), [])
        self.assertEqual(len(self.tmux.model_calls), 2)  # Asked, told why not, never again.

    def test_unusable_reply_is_sent_back_once_with_its_length(self):
        self.tmux.replies = ["chrome-discord\n", "cr-discord\n"]
        self.assertEqual(self.worker(), 0)
        self.assertEqual(self.tmux.name, "✳cr-discord")
        first, second = (kwargs["input"] for _, kwargs in self.tmux.model_calls)
        self.assertEqual(first, LONG_TITLE)
        self.assertTrue(second.startswith(LONG_TITLE + "\n"))
        self.assertIn("chrome-discord", second)
        self.assertIn("14 characters", second)
        self.tmux.name = "bash"
        self.worker()
        self.assertEqual(len(self.tmux.model_calls), 2)  # The second answer is what is cached.
        self.assertEqual(self.tmux.name, "✳cr-discord")

    def test_long_reply_is_cut_before_it_is_sent_back(self):
        self.tmux.replies = ["x" * 5000 + "\n", "cr-discord\n"]
        self.worker()
        second = self.tmux.model_calls[1][1]["input"]
        self.assertLess(len(second), len(LONG_TITLE) + 400)

    def test_failure_of_the_second_ask_is_not_cached(self):
        self.tmux.replies = ["chrome-discord\n"]
        self.tmux.reply = "cr-discord\n"
        real = twn.ask_model
        asked = []

        def flaky(text):
            asked.append(text)
            return None if len(asked) == 2 else real(text)

        with mock.patch.object(twn, "ask_model", flaky):
            self.assertEqual(self.worker(), 0)
            self.assertEqual(self.tmux.renames(), [])
            self.tmux.replies = ["chrome-discord\n"]
            self.worker()
        self.assertEqual(self.tmux.name, "✳cr-discord")

    def test_model_failure_is_not_cached(self):
        self.tmux.model_error = subprocess.TimeoutExpired(["claude"], 60.0)
        self.assertEqual(self.worker(), 0)
        self.assertEqual(self.tmux.renames(), [])
        self.tmux.model_error = None
        self.worker()
        self.assertEqual(len(self.tmux.model_calls), 2)
        self.assertEqual(self.tmux.name, "✳fix-bitly")

    def test_name_is_applied_when_it_cannot_be_cached(self):
        error = OSError(28, "No space left on device")
        with mock.patch.object(twn, "cache_name", side_effect=error), contextlib.redirect_stderr(
            io.StringIO()
        ) as stderr:
            self.assertEqual(self.worker(), 0)
        self.assertEqual(self.tmux.name, "✳fix-bitly")
        self.assertIn("No space left on device", stderr.getvalue())  # For worker.log.

    def test_title_changed_while_asking_does_not_rename(self):
        self.tmux.on_model = lambda: twn.write_title(self.KEY, "a newer title")
        self.assertEqual(self.worker(), 0)
        self.assertEqual(len(self.tmux.model_calls), 1)
        self.assertEqual(self.tmux.renames(), [])

    def test_no_recorded_title_does_nothing(self):
        (self.runtime / "claude-tmux-window-name" / "2542-66.title").unlink()
        self.assertEqual(self.worker(), 0)
        self.assertEqual(self.tmux.model_calls, [])
        self.assertEqual(self.tmux.calls, [])

    def test_abbreviated_title_is_what_the_model_sees(self):
        self.config.write_text('{"abbreviations": {"wafer.space": "ws", "fpgas.online": "fo"}}')
        twn.write_title(self.KEY, "wafer.space missing link verification on main")
        self.tmux.reply = "ws-links\n"
        self.worker()
        sent = self.tmux.model_calls[0][1]["input"]
        self.assertTrue(sent.startswith("ws missing link verification on main\n"))
        self.assertNotIn("wafer", sent)
        self.assertIn("`ws`", sent)  # Told to keep it.
        self.assertNotIn("`fo`", sent)  # Not in this title.
        self.assertEqual(self.tmux.name, "✳ws-links")

    def test_abbreviation_past_the_cut_is_not_mentioned(self):
        self.config.write_text('{"abbreviations": {"wafer.space": "ws"}}')
        twn.write_title(self.KEY, "x" * 250 + " wafer.space")
        self.worker()
        self.assertEqual(self.tmux.model_calls[0][1]["input"], "x" * twn.MAX_TITLE_CHARS)

    def test_abbreviation_failure_asks_about_the_title_as_it_is(self):
        with mock.patch.object(twn, "abbreviate", side_effect=RuntimeError("boom")), contextlib.redirect_stderr(
            io.StringIO()
        ):
            self.worker()
        self.assertEqual(self.tmux.model_calls[0][1]["input"], LONG_TITLE)
        self.assertEqual(self.tmux.name, "✳fix-bitly")

    def test_title_without_abbreviations_is_sent_bare(self):
        self.config.write_text('{"abbreviations": {"wafer.space": "ws"}}')
        self.worker()
        self.assertEqual(self.tmux.model_calls[0][1]["input"], LONG_TITLE)

    def test_changed_abbreviations_ask_again(self):
        twn.write_title(self.KEY, "wafer.space missing link verification on main")
        self.worker()
        self.config.write_text('{"abbreviations": {"wafer.space": "ws"}}')
        self.worker()
        self.assertEqual(len(self.tmux.model_calls), 2)

    def test_only_the_start_of_a_long_title_is_sent(self):
        start = "word " * 60
        self.assertGreater(len(start), twn.MAX_TITLE_CHARS)
        twn.write_title(self.KEY, start + "one ending " * 5000)
        self.worker()
        self.assertEqual(self.tmux.model_calls[0][1]["input"], start[: twn.MAX_TITLE_CHARS])
        self.assertEqual(self.tmux.name, "✳fix-bitly")
        # The cache goes by what was asked.
        twn.write_title(self.KEY, start + "another ending")
        self.tmux.name = "bash"
        self.worker()
        self.assertEqual(len(self.tmux.model_calls), 1)
        self.assertEqual(self.tmux.name, "✳fix-bitly")

    def test_cache_does_not_outlive_the_rules(self):
        # A name or a refusal cached under one limit says nothing under another.
        self.tmux.reply = "abcdefghij-xy\n"  # 13 characters
        self.worker()
        self.assertEqual(self.tmux.renames(), [])
        calls = len(self.tmux.model_calls)
        with mock.patch.object(twn, "MAX_CHARS", 13):
            self.worker()
        self.assertGreater(len(self.tmux.model_calls), calls)
        self.assertEqual(self.tmux.name, "✳abcdefghij-xy")

    def test_manual_name_set_meanwhile(self):
        self.tmux.name = "my-name"
        self.assertEqual(self.worker(), 0)
        self.assertEqual(self.tmux.name, "my-name")

    def test_pane_gone(self):
        self.tmux.name = None
        self.assertEqual(self.worker(), 0)
        self.assertEqual(self.tmux.renames(), [])

    def test_main_runs_the_worker(self):
        self.assertEqual(twn.main(["--worker", self.KEY, "%66"]), 0)
        self.assertEqual(self.tmux.name, "✳fix-bitly")

    def test_main_rejects_other_arguments(self):
        for argv in ([], ["--worker"], ["--worker", "a"], ["x", "a", "b"], ["--worker", "a", "b", "c"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(twn.main(argv), 2)
                self.assertIn("usage:", stderr.getvalue())
        self.assertEqual(self.tmux.model_calls, [])


if __name__ == "__main__":
    unittest.main()
