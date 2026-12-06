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
import pathlib
import unittest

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
            "gsheets rename": "gsheets-rename",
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


if __name__ == "__main__":
    unittest.main()
