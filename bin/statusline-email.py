#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Claude Code status line: account, profile, cwd; model, context, cache, quota used.

Prints e.g. `(me@mith.ro / work) /home/tim/local`, and at the right of the
row `o55  ctx↻ 46% (183k/400k)  cache↻ 12:04PM  5h 24% (2h 14m) 7d 12% (4d 9h)`.
The
working directory comes from the session JSON on stdin
(workspace.current_dir, then cwd).

The profile is claude-profile's name for the config directory the session
runs in: $CLAUDE_PROFILE, which claude-profile sets in a session it starts,
else the directory's name without its `.claude-` (`~/.claude-work` is `work`,
`~/.claude` is `default`). One account can be logged in to several profiles,
so the account alone does not say which settings and plugins are loaded.

In an account's own profile (the profile named as the account, `me@mith.ro`,
or dashed, `me-mith-ro`) the profile is not repeated: the line is
`(⌂me@mith.ro) /home/tim/local`, with the mark claude-profile's picker
gives that profile.

Claude Code pipes session JSON to a status line command on stdin, but that
JSON does not carry the account. The login is stored in ~/.claude.json (or
$CLAUDE_CONFIG_DIR/.claude.json) under "oauthAccount", so read it from there.
The file is re-read on every refresh, so a /login to another account shows up
at once.

Each account gets its own colour so a glance tells them apart. The colour comes
from `claude-profile list --json` (its account_details[].color.xterm), so every
tool shows an account in the same colour. That call is cached for CACHE_TTL
seconds in $XDG_RUNTIME_DIR, keyed on the mtime of claude-profile's
config.json, and capped at PROFILE_TIMEOUT seconds. When claude-profile is
missing, fails, is slow, prints bad JSON or does not list the account, the
colours below are used instead.

Known accounts are pinned, so they keep their colours without claude-profile.
Any other account gets RESERVED_COLOUR, the one colour claude-profile gives
every account without a configured colour: a neutral grey that no configured
account may use, so a new account can never pass for a known one, and two
accounts without a colour look alike ("not set up yet") here as in
claude-profile's other tools.

The right of the row is all from the session JSON, and each part is left out
when Claude Code did not send it (most are missing until the session's first
API response). First the model, short: `o55` for claude-opus-5-5 (Opus 5.5),
`f52` for Fable 5.2, in the family's light colour (MODEL_COLOURS); a model
that is not Claude's is shown by its whole id, in white. `ctx` is
context_window.used_percentage, how full the context window is, and then in
brackets the tokens in it, in thousands (from
context_window.current_usage), over the limit that is a percentage of: green
when it is the model's whole context window (context_window_size), cyan when
Claude Code works to less. Claude Code does not send that limit, so it is
worked back from the other two (limit_in_use): an estimate, not shown while
the context is under 10% full, when it would too often be wrong. `cache` is prompt_cache: the time at which the prompt cache
expires (expires_at) while it is warm, `cold` once it is not. It is a clock
time and not a countdown because the line is only redrawn when something
happens, and the cache expires while nothing does. It is written as the clock
in the tmux status line is (CLOCK_ZONE, CLOCK_FORMAT), whatever the machine's
own zone, so the two can be compared at a glance.

A `↻` on the `ctx` says Claude Code compacts the context by itself at that
limit (the autoCompactEnabled setting), and one on the `cache` that it
compacts a long conversation left idle (idleCompaction). Claude Code does not
send its settings, so these two are read from its settings files, in its
order: managed, the project's local and shared ones, the user's; then, for
autoCompactEnabled, the global config (.claude.json), where /config used to
save it. $DISABLE_AUTO_COMPACT switches the first off and $DISABLE_COMPACT
both. A setting given only on Claude Code's command line cannot be seen.

The quota is the session JSON's rate_limits: for each window in it
(five_hour, seven_day, and any other Claude Code sends) the share of the limit
used, and in brackets the time until the window resets (the week's turns
yellow with under three days to go and red with under one). Each is named (`5h`,
`7d`), but the week alone on the line is not: `12% (4d 9h)`. Claude Code
sends rate_limits only to a claude.ai subscriber (or behind a gateway with a
spend limit), only after the session's first API response, and only the
windows that apply, so the quota can be missing or partial; nothing is shown
for what is not there. The numbers are as old as the session's last API
response: use in another session shows up here with this one's next reply.
Claude Code has no right-aligned field, so these are pushed to the right
with spaces, up to RIGHT_MARGIN columns short of $COLUMNS (which Claude Code
sets to the terminal's width).

Once the line is printed, the session is handed to tmux_window_name.py (next to
this file), which names the tmux window after the session's title. Nothing it
does can change the line or the exit status: a failure there is a traceback on
stderr.
"""

import datetime
import json
import math
import os
import pathlib
import re
import signal
import stat
import subprocess
import sys
import time
import traceback
import unicodedata
import zoneinfo

# Shown in place of any part (account, directory) we cannot find.
UNKNOWN = "???"

# xterm-256 colour numbers.
PINNED_COLOURS = {
    "me@mith.ro": 208,  # orange
    "claude@wafer.space": 33,  # blue
    "claude@mith.ro": 70,  # green
}
# claude-profile's reserved colour: the colour of every account without a
# configured one, whatever its email (grey, #767676, on light and dark alike).
# This is a copy of ReservedXterm in mithro/go-claude-profile's
# internal/colour/colour.go, which its README states under "Colours and
# Chromes", "Accounts without a colour": change them together. `claude-profile
# list --json` reports it with color_source "fallback", and claude-profile
# refuses a config that gives it to an account.
RESERVED_COLOUR = 243


def normalise(email: str) -> str:
    return email.strip().lower()


# How long to wait for `claude-profile list --json`, and how long its answer
# (or its failure) is reused.
PROFILE_TIMEOUT = 0.3
CACHE_TTL = 30.0
CACHE_NAME = "statusline-email-colours.json"
# A real cache is a few hundred bytes; anything bigger is not ours.
CACHE_MAX_BYTES = 64 * 1024


def valid_xterm(value: object) -> bool:
    """An xterm-256 colour as claude-profile gives one: an int from 16 to 255."""
    # bool is an int subclass; true is not a colour.
    return isinstance(value, int) and not isinstance(value, bool) and 16 <= value <= 255


def profile_config_file() -> pathlib.Path:
    config_home = os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config"
    return pathlib.Path(config_home) / "claude-profile" / "config.json"


def cache_file() -> pathlib.Path | None:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    return pathlib.Path(runtime_dir) / CACHE_NAME if runtime_dir else None


def config_mtime() -> int | None:
    try:
        return profile_config_file().stat().st_mtime_ns
    except OSError:
        return None


def parse_profile_list(output: str) -> dict[str, int]:
    """email -> xterm colour from `claude-profile list --json`; bad entries skipped."""
    colours = {}
    try:
        data = json.loads(output)
    except ValueError:
        return colours
    details = data.get("account_details") if isinstance(data, dict) else None
    for entry in details if isinstance(details, list) else []:
        if not isinstance(entry, dict):
            continue
        email = entry.get("email")
        colour = entry.get("color")
        xterm = colour.get("xterm") if isinstance(colour, dict) else None
        if isinstance(email, str) and valid_xterm(xterm):
            colours[normalise(email)] = xterm
    return colours


def stop(proc: subprocess.Popen) -> None:
    """Kill claude-profile's process group without waiting on its pipe.

    A child that left the group may still hold stdout open, so close our end
    rather than read to EOF, and reap claude-profile itself with a bound.
    """
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.stdout.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=PROFILE_TIMEOUT)
    except subprocess.TimeoutExpired:
        pass


def run_claude_profile() -> dict[str, int]:
    """Ask claude-profile; {} when it is missing, fails, is slow or talks nonsense."""
    try:
        proc = subprocess.Popen(
            ["claude-profile", "list", "--json"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            # Its own process group, so a timeout kills any children too and
            # none is left holding the pipe open.
            start_new_session=True,
        )
    except OSError:
        return {}
    try:
        output, _ = proc.communicate(timeout=PROFILE_TIMEOUT)
    except subprocess.TimeoutExpired:
        stop(proc)
        return {}
    except ValueError:  # UnicodeDecodeError: output that is not UTF-8.
        stop(proc)
        return {}
    if proc.returncode != 0:
        return {}
    return parse_profile_list(output)


def read_cache_bytes(path: pathlib.Path) -> bytes | None:
    """The cache file's bytes, if it is a small regular file of ours.

    O_NOFOLLOW refuses a symlink; O_NONBLOCK keeps a FIFO from hanging us.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_size > CACHE_MAX_BYTES
        ):
            return None
        data = os.read(fd, CACHE_MAX_BYTES + 1)
        return data if len(data) <= CACHE_MAX_BYTES else None
    except OSError:
        return None
    finally:
        os.close(fd)


def read_cache(path: pathlib.Path, mtime: int | None, now: float) -> dict[str, int] | None:
    data = read_cache_bytes(path)
    if data is None:
        return None
    try:
        cached = json.loads(data)
    except ValueError:  # Includes UnicodeDecodeError.
        return None
    if not isinstance(cached, dict) or cached.get("config_mtime") != mtime:
        return None
    written = cached.get("written")
    colours = cached.get("colours")
    if not isinstance(written, (int, float)) or not isinstance(colours, dict):
        return None
    if not 0 <= now - written < CACHE_TTL:
        return None
    return {k: v for k, v in colours.items() if isinstance(k, str) and valid_xterm(v)}


def write_cache(path: pathlib.Path, mtime: int | None, now: float, colours: dict[str, int]) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        # O_EXCL|O_NOFOLLOW: never write through a planted symlink or into a
        # file that is not ours. If the name is taken, skip this write.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError:
        return
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"config_mtime": mtime, "written": now, "colours": colours}, f)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def profile_colours() -> dict[str, int]:
    """claude-profile's colours, from the cache while it is fresh."""
    mtime = config_mtime()
    now = time.time()
    path = cache_file()
    if path is not None:
        cached = read_cache(path, mtime, now)
        if cached is not None:
            return cached
    colours = run_claude_profile()
    if path is not None:
        write_cache(path, mtime, now, colours)
    return colours


def colour_for(email: str) -> int:
    email = normalise(email)
    try:
        colour = profile_colours().get(email)
    except Exception:  # Never let a bug here blank or break the status line.
        colour = None
    if colour is not None:
        return colour
    if email in PINNED_COLOURS:
        return PINNED_COLOURS[email]
    return RESERVED_COLOUR


# claude-profile's picker marks an account's own profile with this.
OWN_PROFILE_MARK = "\u2302"  # ⌂ HOUSE


def is_own_profile(email: str, profile: str) -> bool:
    """Whether `profile` is the account's own: named as the account, or dashed.

    The rule is claude-profile's (its README, "An account's own profile";
    config.Dashed in mithro/go-claude-profile): `me@example.org`, or the same
    with `@` and `.` written as `-`.
    """
    own = normalise(email)
    return bool(own) and profile.lower() in (own, own.replace("@", "-").replace(".", "-"))


def coloured(email: str, profile: str = "") -> str:
    """The account, in its colour: `(⌂email)` in its own profile, else `(email / profile)`."""
    if profile and is_own_profile(email, profile):
        label = f"{OWN_PROFILE_MARK}{email}"
    else:
        label = f"{email} / {profile}" if profile else email
    return f"\033[38;5;{colour_for(email)}m({label})\033[0m"


def printable(name: str) -> str:
    """`name` with control characters dropped, so it cannot move the cursor."""
    return "".join(ch for ch in name if ch.isprintable())


def profile_name() -> str:
    """claude-profile's name for the profile this session runs in."""
    name = printable(os.environ.get("CLAUDE_PROFILE", "")).strip()
    if name:
        return name
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    if not config_dir:
        return "default"
    base = printable(pathlib.Path(config_dir).name)
    if base == ".claude":
        return "default"
    return base.removeprefix(".claude-") or UNKNOWN


def config_file() -> pathlib.Path:
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    if config_dir:
        return pathlib.Path(config_dir) / ".claude.json"
    return pathlib.Path.home() / ".claude.json"


def parse_session(session_json: str) -> object:
    """The JSON Claude Code pipes in, or None when it is missing or malformed."""
    try:
        return json.loads(session_json)
    except (ValueError, RecursionError):  # Malformed, a 5000-digit number, nested too deep.
        return None


def session_cwd(session: object) -> str:
    """The session's working directory, from the parsed session JSON.

    Falls back to our own cwd (Claude Code starts us in the session's) when
    the JSON was missing or malformed, or lacks the field.
    """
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


def without_controls(name: str) -> str:
    """`name` without its control characters (ESC, newline, tab: category Cc).

    Less than printable() drops: a directory may be named with a no-break
    space or a joined emoji, and is shown as it is named.
    """
    return "".join(ch for ch in name if unicodedata.category(ch) != "Cc")


def cwd_part(cwd: str) -> str:
    """The directory, in the bold blue of the Debian bash prompt.

    No user@host: tmux's status bar already shows the host. Control characters
    in the name are dropped: it cannot move the cursor, colour the row or
    upset the count of its width.
    """
    return f"\033[01;34m{without_controls(str(cwd))}\033[00m"


# The most read of the global config (.claude.json: a few hundred KB, more with
# many projects) and of a settings file (a few KB).
CONFIG_MAX_BYTES = 64 * 1024 * 1024
SETTINGS_MAX_BYTES = 1024 * 1024


def read_json_object(path: pathlib.Path, max_bytes: int = CONFIG_MAX_BYTES) -> dict | None:
    """The JSON object in `path`; None if it is missing, unreadable or not one.

    Only a regular file of at most `max_bytes` is read, and never waited for:
    a settings file is wherever the project says it is, and a FIFO or
    /dev/zero behind that name must not hang the status line or fill memory.
    A symlink is followed, as Claude Code follows it.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except (OSError, ValueError):  # ValueError: a NUL in the path.
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        chunks = []
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if remaining <= 0:  # It grew past the limit while being read.
            return None
        # ValueError covers malformed JSON and a file that is not UTF-8;
        # RecursionError, JSON nested too deep to be anything of ours.
        data = json.loads(b"".join(chunks).decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    finally:
        os.close(fd)
    return data if isinstance(data, dict) else None


def account_part() -> str:
    config = read_json_object(config_file())
    account = config.get("oauthAccount") if isinstance(config, dict) else None
    email = account.get("emailAddress") if isinstance(account, dict) else None
    profile = profile_name()
    # An unknown account is uncoloured, so it cannot pass for a real one.
    if email and isinstance(email, str):
        return coloured(email, profile)
    return f"({UNKNOWN} / {profile})"


# Windows shown first, in this order, under these names; any other window
# follows by name, under its key (seven_day_opus is `7d opus`).
WINDOW_LABELS = {"five_hour": "5h", "seven_day": "7d", "spend_limit": "spend"}
# xterm colours of the right of the row: the context and the cache grey, the
# quota white, then yellow and red as a warning. White is the ANSI colour, as
# the terminal's own text colour cannot be had: Claude Code draws text without
# a colour, or in the default colour (39), in its dim grey (38;5;246). The levels are those of Claude Code's own usage
# meter (75% and 90% used), for the context window as for a rate limit window.
QUOTA_COLOUR = "37"
CONTEXT_COLOUR = "38;5;245"
WARNING_COLOUR = "33"
CRITICAL_COLOUR = "31"
# The context limit in use: green when it is the model's whole context window,
# cyan when Claude Code keeps the context under less than the model could hold.
LIMIT_WHOLE_COLOUR = "32"
LIMIT_LESS_COLOUR = "36"
# On the `ctx` when Claude Code compacts the context at that limit by itself,
# and on the `cache` when it compacts a long conversation left idle.
COMPACT_MARK = "\u21bb"  # ↻ CLOCKWISE OPEN CIRCLE ARROW
# Claude Code's managed settings on Linux; they win over every other file.
MANAGED_SETTINGS = pathlib.Path("/etc/claude-code/managed-settings.json")
USED_HIGH = (75, WARNING_COLOUR)  # percent used, at or over which: yellow
USED_FULL = (90, CRITICAL_COLOUR)  # red
# The time until the week resets has its own warning: yellow with under three
# days of the week to go, red with under one. Only the week's (seven_day and
# its per-model windows): a five-hour window never has a day to go.
RESET_SOON = (3 * 24 * 3600, WARNING_COLOUR)  # seconds left, under which: yellow
RESET_NEXT = (24 * 3600, CRITICAL_COLOUR)  # red
# The clock of the tmux status line, so a time here reads as the time there.
# A copy of status-right in ~/.tmux.conf, which runs
# `TZ="Australia/Adelaide" date +"%I:%M%p"`: change them together.
CLOCK_ZONE = "Australia/Adelaide"
CLOCK_FORMAT = "%I:%M%p"
# Columns kept free at the end of the row. Claude Code's statusline page: "make
# it at least four columns narrower than the terminal", or it is cut short.
RIGHT_MARGIN = 4
# Between the parts at the right, and between the directory and them when
# they cannot be pushed to the right.
GAP = "  "


def tinted(text: str, colour: str) -> str:
    return f"\033[{colour}m{text}\033[0m"


def format_remaining(seconds: float) -> str:
    """A time until a reset in its two largest units: `4d 9h`, `2h 14m`, `14m`."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "<1m"
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def window_label(key: str, alone: bool = False) -> str:
    """The short name of a rate limit window, from its key in rate_limits.

    `alone`, as the one window on the line, the week needs no name: seven_day
    is "", and seven_day_opus is `opus`.
    """
    for known in ("five_hour", "seven_day"):
        if key == known or key.startswith(known + "_"):
            name = "" if alone and known == "seven_day" else WINDOW_LABELS[known]
            rest = key[len(known) + 1 :].replace("_", " ")
            return printable(f"{name} {rest}".strip())
    return printable(WINDOW_LABELS.get(key, key.replace("_", " ")))


# Larger than any count of tokens or time in seconds (or in milliseconds) that
# means anything: a larger number is not shown as one.
NUMBER_MAX = 1e15


def is_number(value: object) -> bool:
    """A finite JSON number of a sane size. bool is an int subclass; true is not a number."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and abs(value) <= NUMBER_MAX
    except OverflowError:  # An int too large to be a float.
        return False


def used_percent(value: float) -> int:
    """A percentage used as Claude Code's /usage shows it: 0 to 100, to the nearest."""
    return int(min(100.0, max(0.0, value)) + 0.5)


def used_colour(used: int, colour: str) -> str:
    """`colour`, or the warning colour of that much used."""
    for threshold, warning in (USED_HIGH, USED_FULL):
        if used >= threshold:
            colour = warning
    return colour


def clock(when: float) -> str:
    """A time as the tmux status line writes it: `12:04PM`, in CLOCK_ZONE.

    In the machine's own zone if it has no data for CLOCK_ZONE.
    """
    try:
        zone = zoneinfo.ZoneInfo(CLOCK_ZONE)
    except (zoneinfo.ZoneInfoNotFoundError, OSError, ValueError):
        zone = None
    return datetime.datetime.fromtimestamp(when, zone).strftime(CLOCK_FORMAT)


def reset_colour(key: str, seconds: float, colour: str) -> str:
    """`colour`, or the warning colour of a week with that long to go."""
    if key == "seven_day" or key.startswith("seven_day_"):
        for threshold, warning in (RESET_SOON, RESET_NEXT):
            if seconds < threshold:
                colour = warning
    return colour


def window_part(key: str, window: object, now: float, alone: bool = False) -> str:
    """One window, e.g. `5h 24% (2h 14m)`; "" if it has no quota.

    The percentage and the time each in its own colour.
    """
    if not isinstance(window, dict) or not is_number(window.get("used_percentage")):
        return ""
    used = used_percent(window["used_percentage"])
    text = f"{window_label(key, alone)} {used}%".strip()
    colour = used_colour(used, QUOTA_COLOUR)
    resets_at = window.get("resets_at")
    if not is_number(resets_at):
        return tinted(text, colour)
    if resets_at <= now:
        # The window has reset, so its numbers are the last window's.
        # Claude Code drops such a window itself; this is for a late run.
        return ""
    remaining = f"({format_remaining(resets_at - now)})"
    remaining_colour = reset_colour(key, resets_at - now, QUOTA_COLOUR)
    if remaining_colour == colour:
        return tinted(f"{text} {remaining}", colour)
    return f"{tinted(text, colour)} {tinted(remaining, remaining_colour)}"


# The parts of context_window.current_usage that are in the context: what the
# last API call read. Claude Code's statusline page works used_percentage out
# from the same three ("input tokens only": not output_tokens).
CONTEXT_TOKENS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def context_tokens(context: dict) -> int | None:
    """The tokens in the context window; None when Claude Code has no count.

    Its statusline page: current_usage is "null or all zeros" before the first
    API call and after /compact, and both are to be treated as empty.
    """
    usage = context.get("current_usage")
    if not isinstance(usage, dict):
        return None
    counts = [usage.get(name) for name in CONTEXT_TOKENS]
    total = int(sum(count for count in counts if is_number(count) and count >= 0))
    return total if total > 0 else None


def session_project_dir(session: object) -> str | None:
    """The directory whose .claude/ holds the project's settings; None if unknown."""
    workspace = session.get("workspace") if isinstance(session, dict) else None
    if isinstance(workspace, dict) and isinstance(workspace.get("project_dir"), str) and workspace["project_dir"]:
        return workspace["project_dir"]
    cwd = session_cwd(session)
    return cwd if isinstance(cwd, str) and cwd and cwd != UNKNOWN else None


def user_settings_file() -> pathlib.Path:
    """The user's settings.json: in $CLAUDE_CONFIG_DIR, else in ~/.claude.

    Not beside the global config: without $CLAUDE_CONFIG_DIR that is
    ~/.claude.json, in the home directory, and the settings are in ~/.claude.
    """
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    return (pathlib.Path(config_dir) if config_dir else pathlib.Path.home() / ".claude") / "settings.json"


def settings_files(session: object) -> list[pathlib.Path]:
    """Claude Code's settings files, the one that wins first.

    Its settings page: "Managed settings > Command line > Project local >
    Shared project > User". The command line cannot be seen from here.
    """
    files = [MANAGED_SETTINGS]
    project = session_project_dir(session)
    if project is not None:
        files += [pathlib.Path(project, ".claude", name) for name in ("settings.local.json", "settings.json")]
    return files + [user_settings_file()]


def boolean_setting(session: object, name: str) -> bool | None:
    """A true/false setting as Claude Code would read it, from the files alone; None if unset."""
    for path in settings_files(session):
        settings = read_json_object(path, SETTINGS_MAX_BYTES)
        if settings is not None and isinstance(settings.get(name), bool):
            return settings[name]
    return None


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def auto_compact_on(session: object) -> bool:
    """Whether Claude Code compacts the context by itself when it fills up.

    The autoCompactEnabled setting, on unless set otherwise: in a settings
    file, or where /config used to save it, the global config (.claude.json).
    $DISABLE_AUTO_COMPACT switches it off, as $DISABLE_COMPACT does all
    compaction. Claude Code does not send this, so it is read as Claude Code
    reads it, but for what only it knows (a command line flag).
    """
    if env_flag("DISABLE_COMPACT") or env_flag("DISABLE_AUTO_COMPACT"):
        return False
    enabled = boolean_setting(session, "autoCompactEnabled")
    if enabled is None:
        legacy = read_json_object(config_file())
        enabled = legacy.get("autoCompactEnabled") if legacy is not None else None
    return enabled if isinstance(enabled, bool) else True


def idle_compaction_on(session: object) -> bool:
    """Whether Claude Code compacts a long conversation left idle.

    The idleCompaction setting, on unless set to false. Claude Code's prompt
    caching page: "If you leave a long conversation idle while it is on the
    one-hour TTL, Claude Code can compact it. To turn idle compaction off, set
    `idleCompaction` to `false`".
    """
    if env_flag("DISABLE_COMPACT"):
        return False
    return boolean_setting(session, "idleCompaction") is not False


def thousands(tokens: float) -> str:
    return f"{int(tokens / 1000 + 0.5)}k"


# Sizes a limit is taken to be a multiple of, the roundest first.
LIMIT_STEPS = (100_000, 50_000, 10_000, 5_000, 1_000)
# The percentage used under which no limit is worked out: a whole percent of a
# nearly empty context allows too many limits (from 5% used of a 1M window the
# wrong one would be shown one time in ten, and half the time from 1%).
LIMIT_MIN_USED = 10


def limit_in_use(tokens: int, used: float, size: float | None) -> int | None:
    """The context limit used_percentage is a percentage of; None if unknown.

    Claude Code sends the model's context window (context_window_size) but not
    the limit it works to, which can be less (400k of a 1M window). So it is
    worked back from the tokens and the percentage: `tokens` being `used`
    percent of it, to the whole percent Claude Code sends. That leaves a range
    (too wide under LIMIT_MIN_USED percent: None), from which comes the
    roundest size, and of those the nearest to tokens / used. Never over
    `size`. So a limit that is not a round size is shown as the round one next
    to it, and one just under the window as the window.
    """
    if tokens < 1000 or used < LIMIT_MIN_USED:
        return None
    point = tokens * 100 / used
    # The percentage may have been rounded down (up to a whole percent under
    # the truth) or to the nearest (up to half a percent over it).
    low = tokens * 100 / (used + 1)
    high = tokens * 100 / (used - 0.5) if used > 0.5 else point * 2
    if size is not None:
        if low >= size:
            return int(size)
        high = min(high, size)
        point = min(point, size)
    for step in LIMIT_STEPS:
        first = math.ceil(low / step) * step
        if first <= high:
            last = math.floor(high / step) * step
            nearest = int(point / step + 0.5) * step
            return int(min(max(nearest, first), last))
    return int(point + 0.5)


# The colour of each Claude model family's short name: light ones, so they
# sit with the grey beside them and do not pass for an account's colour.
# Mythos is the gold beside Fable's peach. Any other model is OTHER_MODEL_COLOUR.
MODEL_COLOURS = {
    "opus": "38;5;183",  # light plum
    "sonnet": "38;5;157",  # pale green
    "haiku": "38;5;117",  # sky blue
    "fable": "38;5;223",  # pale peach
    "mythos": "38;5;222",  # light gold
}
# A Claude family not in MODEL_COLOURS, and a model that is not Claude's: the
# white of the quota.
OTHER_MODEL_COLOUR = QUOTA_COLOUR
# The most version numbers in a short name: a version is two or three.
MODEL_VERSION_MAX = 3


def model_short(name: str, is_id: bool = True) -> tuple[str, str] | None:
    """`("o55", "opus")` from `claude-opus-5-5`; None if not a Claude model's.

    Only the words after `claude` count, so a provider's region or account
    before it (`arn:aws:bedrock:us-east-2:...claude-opus-5-5`) is left out.
    The family's initial, then the version's numbers: the first run of one or
    two digit words, so a date (`-20250514`), a `[1m]` and a provider's
    `-v1:0` are left out too, wherever the family is (`claude-3-5-sonnet` is
    `s35`). The family is one of MODEL_COLOURS, or else the first word.

    An id without `claude` is not a Claude model's: a Qwen's, a GPT's, or
    `llama-3-haiku-8b`. Not `is_id`, a display name (`Opus 5.5`) may lack
    it, but then must name a family in MODEL_COLOURS.
    """
    words = [word for word in re.split(r"[^a-z0-9]+", name.lower().split("[")[0].split("(")[0]) if word]
    claude = "claude" in words
    if claude:
        words = words[words.index("claude") + 1 :]
    elif is_id:
        return None
    family = next((word for word in words if word in MODEL_COLOURS), None)
    if family is None and claude:
        family = next((word for word in words if word.isalpha()), None)
    versions = []
    for word in words:
        if re.fullmatch(r"[0-9]{1,2}", word):
            versions.append(word)
        elif versions:
            break
    if family is None or not versions:
        return None
    return family[0] + "".join(versions[:MODEL_VERSION_MAX]), family


def model_part(session: object) -> str:
    """The session's model, e.g. `o55` for Opus 5.5; "" when the session JSON has none.

    Short (model_short), in its family's colour, from model.id. An id that
    does not shorten is shown whole, in white, whatever the display_name: a
    session whose opus alias runs a Qwen (tt-claude) must not show as Opus.
    Only without an id is model.display_name used, the same way. Control
    characters are dropped, as from the profile's name, but any other space
    (a no-break space) is written as a plain one first, so the words do not
    run together.
    """
    model = session.get("model") if isinstance(session, dict) else None
    if not isinstance(model, dict):
        return ""
    names = {}
    for key in ("id", "display_name"):
        name = model.get(key)
        if isinstance(name, str):
            name = printable("".join(" " if unicodedata.category(ch) == "Zs" else ch for ch in name)).strip()
            if name:
                names[key] = name
    key = "id" if "id" in names else "display_name" if "display_name" in names else None
    if key is None:
        return ""
    short = model_short(names[key], is_id=key == "id")
    if short is None:
        return tinted(names[key], OTHER_MODEL_COLOUR)
    text, family = short
    return tinted(text, MODEL_COLOURS.get(family, OTHER_MODEL_COLOUR))


def context_part(session: object, compacts: bool = False) -> str:
    """How full the context window is, e.g. `ctx 46% (183k/400k)`; "" before Claude Code knows.

    The percentage, then the tokens and the limit in use in thousands, each
    only if it is known. The limit in its own colour: whether it is the
    model's whole context window. COMPACT_MARK on the `ctx` if Claude Code
    `compacts` the context by itself.
    """
    context = session.get("context_window") if isinstance(session, dict) else None
    if not isinstance(context, dict):
        return ""
    words = ["ctx" + (COMPACT_MARK if compacts else "")]
    colour = CONTEXT_COLOUR
    used = context.get("used_percentage")
    if is_number(used):
        words.append(f"{used_percent(used)}%")
        colour = used_colour(used_percent(used), CONTEXT_COLOUR)
    tokens = context_tokens(context)
    if tokens is None:
        return tinted(" ".join(words), colour) if len(words) > 1 else ""
    words.append(f"({thousands(tokens)}")
    size = context.get("context_window_size")
    size = size if is_number(size) and size >= 1000 else None
    # From the percentage as sent, but no more than all of it.
    limit = limit_in_use(tokens, min(used, 100.0), size) if is_number(used) else None
    if limit is None:
        return tinted(" ".join(words) + ")", colour)
    if size is None:
        return tinted(f"{' '.join(words)}/{thousands(limit)})", colour)
    limit_colour = LIMIT_WHOLE_COLOUR if limit >= size else LIMIT_LESS_COLOUR
    return tinted(" ".join(words) + "/", colour) + tinted(thousands(limit), limit_colour) + tinted(")", colour)


def cache_part(session: object, now: float, compacts: bool = False) -> str:
    """When the prompt cache expires: `cache 12:04PM`, or `cache cold`.

    While it is warm, COMPACT_MARK on the `cache` if Claude Code `compacts` a
    long conversation left idle.
    """
    mark = COMPACT_MARK if compacts else ""
    cache = session.get("prompt_cache") if isinstance(session, dict) else None
    warm = cache.get("warm") if isinstance(cache, dict) else None
    if not isinstance(warm, bool):
        return ""
    expires_at = cache.get("expires_at")
    if not warm or (is_number(expires_at) and expires_at <= now):
        return tinted("cache cold", WARNING_COLOUR)
    if not is_number(expires_at):
        return tinted(f"cache{mark} warm", CONTEXT_COLOUR)
    return tinted(f"cache{mark} {clock(expires_at)}", CONTEXT_COLOUR)


def quota_part(session: object, now: float) -> str:
    """The quota used in each of the session's rate limit windows; "" if none."""
    limits = session.get("rate_limits") if isinstance(session, dict) else None
    if not isinstance(limits, dict):
        return ""
    known = [key for key in WINDOW_LABELS if key in limits]
    others = sorted(key for key in limits if isinstance(key, str) and key not in WINDOW_LABELS)
    # Per-model windows sit with the window they belong to, before the spend limit.
    order = [key for key in known if key != "spend_limit"] + others + [key for key in known if key == "spend_limit"]
    shown = [key for key in order if window_part(key, limits[key], now)]
    return " ".join(window_part(key, limits[key], now, alone=len(shown) == 1) for key in shown)


def display_width(text: str) -> int:
    """The terminal columns `text` takes: colour codes none, wide characters two."""
    width = 0
    in_escape = False
    for ch in text:
        if in_escape:
            # A colour code is ESC [ ... m; ours hold only digits and `;`.
            in_escape = ch != "m"
        elif ch == "\033":
            in_escape = True
        elif unicodedata.combining(ch) or not ch.isprintable():
            continue
        else:
            width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


MAX_COLUMNS = 2000


def terminal_columns() -> int | None:
    """The terminal's width, which Claude Code puts in $COLUMNS; None if it did not."""
    try:
        columns = int(os.environ.get("COLUMNS", ""))
    except ValueError:
        return None
    # No terminal is MAX_COLUMNS wide: a larger number is not padded out to.
    return columns if 0 < columns <= MAX_COLUMNS else None


def layout(left: str, right: str, columns: int | None) -> str:
    """`left`, and `right` ending RIGHT_MARGIN columns short of the terminal's edge.

    Without a known width, or with too little room, `right` follows `left`
    after GAP and Claude Code cuts the row where it must.
    """
    if not right:
        return left
    if columns is None:
        return left + GAP + right
    padding = columns - RIGHT_MARGIN - display_width(left) - display_width(right)
    return left + " " * max(padding, len(GAP)) + right


def has_object(session: object, key: str) -> bool:
    return isinstance(session, dict) and isinstance(session.get(key), dict)


def right_part(session: object, now: float) -> str:
    """The model, the context, the cache and the quota, each only if the session has it."""
    parts = []
    for part in (
        lambda: model_part(session),
        # The settings are read only for a part the session has.
        lambda: context_part(session, has_object(session, "context_window") and auto_compact_on(session)),
        lambda: cache_part(session, now, has_object(session, "prompt_cache") and idle_compaction_on(session)),
        lambda: quota_part(session, now),
    ):
        try:
            parts.append(part())
        except Exception:  # A bug in one part costs that part, not the line.
            traceback.print_exc()
    return GAP.join(part for part in parts if part)


def status_line(session: object) -> str:
    left = f"{account_part()} {cwd_part(session_cwd(session))}"
    return layout(left, right_part(session, time.time()), terminal_columns())


def name_window(session: object) -> None:
    """Name the tmux window after the session. Never raises."""
    try:
        # Imported here so that a broken or missing module costs the window
        # name and not the status line.
        import tmux_window_name

        tmux_window_name.update(session)
    except Exception:
        traceback.print_exc()


def main() -> int:
    # Always read stdin to the end so Claude Code never blocks writing to us.
    session = parse_session(sys.stdin.read())
    # Flushed before the window is named: Claude Code cancels a status line
    # command that outlives the next refresh, and the line matters more.
    print(status_line(session), flush=True)
    name_window(session)
    return 0


if __name__ == "__main__":
    sys.exit(main())
