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

import importlib.util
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
    def test_slugify(self):
        cases = {
            "gsheets fix": "gsheets-fix",
            "  Fix:  bit.ly links!! ": "fix-bit.ly-links",
            "g2n-ping-fix": "g2n-ping-fix",
            "ng-sw-lib-#19": "ng-sw-lib-19",
            "АльфаРомео": "альфаромео",
            "???": "",
            "": "",
        }
        for title, slug in cases.items():
            with self.subTest(title=title):
                self.assertEqual(twn.slugify(title), slug)

    def test_fits(self):
        self.assertTrue(twn.fits("gmail-zen"))
        self.assertTrue(twn.fits("g2n-ping-fix"))  # 12 chars, 3 words
        self.assertFalse(twn.fits("g2n-sheet-fix"))  # 13 chars
        self.assertFalse(twn.fits("a-b-c-d"))  # 4 words
        self.assertFalse(twn.fits(""))

    def test_valid_name(self):
        for good in ("net", "tt-vga-cap", "f.o-bom", "g2n-ping-fix"):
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

    def __call__(self, argv, **kwargs):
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
        env = {"TMUX": "/x/main,2542,0", "TMUX_PANE": "%66", "XDG_RUNTIME_DIR": tmp.name}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmux = FakeTmux()
        patcher = mock.patch.object(twn.subprocess, "run", self.tmux)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(twn.subprocess, "Popen")
        self.popen = patcher.start()
        self.addCleanup(patcher.stop)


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
        self.assertEqual(argv[2:], ["--worker", "2542-66", "%66", LONG_TITLE])
        self.assertTrue(self.popen.call_args.kwargs["start_new_session"])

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
        for session in (None, "x", {}, {"session_name": ""}, {"session_name": 5}, {"session_name": "???"}):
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


if __name__ == "__main__":
    unittest.main()
