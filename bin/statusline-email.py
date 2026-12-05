#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Claude Code status line: the logged-in claude.ai account, then the cwd.

Prints e.g. `(me@mith.ro) /home/tim/local`. The working directory
comes from the session JSON on stdin (workspace.current_dir, then cwd).

Claude Code pipes session JSON to a status line command on stdin, but that
JSON does not carry the account. The login is stored in ~/.claude.json (or
$CLAUDE_CONFIG_DIR/.claude.json) under "oauthAccount", so read it from there.
The file is re-read on every refresh, so a /login to another account shows up
at once.

Each account gets its own colour so a glance tells them apart. Known accounts
are pinned: hashing just three emails onto a colour wheel collides too easily
(claude@wafer.space and claude@mith.ro land 8 degrees apart). Any other
account is hashed onto FALLBACK_COLOURS, which shares no colour with the
pinned ones, so a new account can never pass for a known one. The hash is
claude-profile's (32-bit FNV-1a of the trimmed, lower-cased email, modulo 6,
over the same palette), so an unconfigured account gets the same colour here
as in claude-profile's other tools.
"""

import json
import os
import pathlib
import sys

# Shown in place of any part (account, directory) we cannot find.
UNKNOWN = "???"

# xterm-256 colour numbers.
PINNED_COLOURS = {
    "me@mith.ro": 42,  # green
    "claude@wafer.space": 39,  # blue
    "claude@mith.ro": 208,  # orange
}
# claude-profile's fallback palette, in its order.
FALLBACK_COLOURS = [141, 204, 220, 51, 170, 118]  # purple pink yellow cyan magenta lime


def normalise(email: str) -> str:
    return email.strip().lower()


def fnv1a_32(data: bytes) -> int:
    h = 0x811C9DC5
    for byte in data:
        h = ((h ^ byte) * 0x01000193) & 0xFFFFFFFF
    return h


def fallback_colour(email: str) -> int:
    """claude-profile's fallback colour for an account with none configured.

    claude-profile also steps past palette entries that a configured colour
    already uses; that needs its config, so it is left out here. With no
    colours configured the two always agree.
    """
    index = fnv1a_32(normalise(email).encode()) % len(FALLBACK_COLOURS)
    return FALLBACK_COLOURS[index]


def colour_for(email: str) -> int:
    email = normalise(email)
    if email in PINNED_COLOURS:
        return PINNED_COLOURS[email]
    return fallback_colour(email)


def coloured(email: str) -> str:
    return f"\033[38;5;{colour_for(email)}m({email})\033[0m"


def config_file() -> pathlib.Path:
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    if config_dir:
        return pathlib.Path(config_dir) / ".claude.json"
    return pathlib.Path.home() / ".claude.json"


def session_cwd(session_json: str) -> str:
    """The session's working directory, from the JSON Claude Code pipes in.

    Falls back to our own cwd (Claude Code starts us in the session's) when
    the JSON is missing, malformed or lacks the field.
    """
    try:
        session = json.loads(session_json)
    except json.JSONDecodeError:
        session = None
    if isinstance(session, dict):
        workspace = session.get("workspace")
        if isinstance(workspace, dict) and workspace.get("current_dir"):
            return workspace["current_dir"]
        if session.get("cwd"):
            return session["cwd"]
    try:
        return os.getcwd()
    except OSError:  # e.g. the directory was deleted under us
        return UNKNOWN


def cwd_part(cwd: str) -> str:
    """The directory, in the bold blue of the Debian bash prompt.

    No user@host: tmux's status bar already shows the host.
    """
    return f"\033[01;34m{cwd}\033[00m"


def account_part() -> str:
    try:
        # ValueError covers malformed JSON and a file that is not UTF-8.
        config = json.loads(config_file().read_text())
    except (OSError, ValueError):
        config = None
    account = config.get("oauthAccount") if isinstance(config, dict) else None
    email = account.get("emailAddress") if isinstance(account, dict) else None
    # An unknown account is uncoloured, so it cannot pass for a real one.
    return coloured(email) if email and isinstance(email, str) else f"({UNKNOWN})"


def main() -> int:
    # Always read stdin to the end so Claude Code never blocks writing to us.
    cwd = session_cwd(sys.stdin.read())
    print(f"{account_part()} {cwd_part(cwd)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
