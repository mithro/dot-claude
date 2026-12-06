"""Name the tmux window after the Claude session running in it.

Called by statusline-email.py on every status line refresh, with the session
JSON Claude Code pipes in. `session_name` there is the `/rename` (or `--name`)
title when one is set and Claude's generated title otherwise.

A window name is at most MAX_WORDS lowercase words joined by dashes and at
most MAX_CHARS characters, so that windows 0-9 fit across a 192 column status
bar (11 columns per name on average, marker included; the arithmetic is in
docs/superpowers/specs/2026-12-06-tmux-window-name-design.md).

Names set here start with MARKER. That is what shows a name was set
automatically, and it is also the only record of ownership: a window is
renamed only while its name is a shell default or starts with MARKER. Give a
window any other name and it is never touched again.

stdlib only: this runs inside the status line, on every refresh.
"""

# Leads every name set here; Claude Code puts the same glyph on its own titles.
MARKER = "✳"
# What the model is asked to stay within.
TARGET_CHARS = 10
# Longer names are refused, marker not counted.
MAX_CHARS = 12
MAX_WORDS = 3
# Names a window has before anybody has named it.
DEFAULT_NAMES = frozenset({"bash", "zsh", "sh", "claude", "claude-resume"})


def _word_char(char: str) -> bool:
    return char.isalnum() or char == "."


def slugify(title: str) -> str:
    """Lowercase, with every run of anything but letters, digits and dots as one dash."""
    dashed = "".join(char if _word_char(char) else "-" for char in title.lower())
    return "-".join(word for word in dashed.split("-") if word)


def valid_name(name: str) -> bool:
    """Whether name may be given to a window (without MARKER)."""
    if not name or len(name) > MAX_CHARS or name != name.lower():
        return False
    words = name.split("-")
    if len(words) > MAX_WORDS:
        return False
    if not any(char.isalnum() for char in name):
        return False
    return all(word and all(_word_char(char) for char in word) for word in words)


def fits(slug: str) -> bool:
    """Whether a slugified title can be the name as it stands."""
    return valid_name(slug)


def ownable(window_name: str) -> bool:
    """Whether a window with this name is ours to rename."""
    return window_name in DEFAULT_NAMES or window_name.startswith(MARKER)
