#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Tests for statusline-email.py.

    uv run --no-project bin/test_statusline_email.py

Temporary files go under the repository's .tmp/ (gitignored), never /tmp.
"""

import importlib.util
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
TMP_ROOT = HERE.parent / ".tmp"


def load_statusline():
    spec = importlib.util.spec_from_file_location("statusline_email", HERE / "statusline-email.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


statusline = load_statusline()


class FallbackHashTest(unittest.TestCase):
    def test_fnv1a_32_reference_values(self):
        self.assertEqual(statusline.fnv1a_32(b""), 0x811C9DC5)
        self.assertEqual(statusline.fnv1a_32(b"a"), 0xE40C292C)
        self.assertEqual(statusline.fnv1a_32(b"foobar"), 0xBF9CF968)

    def test_matches_claude_profile_readme_examples(self):
        # claude-profile README, "Colours and Chromes": with no colours configured.
        examples = {
            "me@example.com": 170,
            "claude@example.com": 220,
            "claude@example.org": 204,
            "a@example.com": 118,
        }
        for email, xterm in examples.items():
            with self.subTest(email=email):
                self.assertEqual(statusline.fallback_colour(email), xterm)

    def test_trims_and_lower_cases(self):
        self.assertEqual(statusline.fallback_colour("  Me@Example.COM \n"), 170)

    def test_pinned_wins_over_fallback(self):
        for email, xterm in statusline.PINNED_COLOURS.items():
            with self.subTest(email=email):
                self.assertEqual(statusline.colour_for(email.upper()), xterm)

    def test_fallback_palette_shares_nothing_with_pinned(self):
        self.assertFalse(set(statusline.FALLBACK_COLOURS) & set(statusline.PINNED_COLOURS.values()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
