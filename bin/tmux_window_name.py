"""Name the tmux window after the Claude session running in it.

Called by statusline-email.py on every status line refresh, with the session
JSON Claude Code pipes in. `session_name` there is the `/rename` (or `--name`)
title when one is set and Claude's generated title otherwise.

A window name is at most MAX_WORDS words of a-z and 0-9 joined by dashes, nothing
else, and at most MAX_CHARS characters, so that windows 0-9 fit across a 192
column status bar (11 columns per name on average, marker included; the
arithmetic is in docs/superpowers/specs/2026-12-06-tmux-window-name-design.md).

Names set here start with MARKER. That is what shows a name was set
automatically, and it is also the only record of ownership: a window is
renamed only while its name is a shell default or starts with MARKER. Give a
window any other name and it is never touched again.

The last title handled for each pane is kept in $XDG_RUNTIME_DIR, so a refresh
with an unchanged title costs one small file read and runs nothing. The names
the model gave are kept in the Claude directory (cache/tmux-window-name), so a
title is asked about once, reboots included.

tmux_window_name.json, beside this file, lists known abbreviations as
regular expressions (`tiny.?tapeout` is always `tt`), matched as whole words
in any case. They are put into the title before anything
else, so they also make titles fit that otherwise would go to the model. The
file is read only when a title has changed.

stdlib only: this runs inside the status line, on every refresh.
"""

import hashlib
import json
import os
import pathlib
import re
import string
import subprocess
import sys
import traceback

# Leads every name set here; Claude Code puts the same glyph on its own titles.
MARKER = "✳"
# What the model is asked to stay within.
TARGET_CHARS = 10
# Longer names are refused, marker not counted.
MAX_CHARS = 12
MAX_WORDS = 3
# Names a window has before anybody has named it.
DEFAULT_NAMES = frozenset({"bash", "zsh", "sh", "claude", "claude-resume"})


# All a name is made of, with dashes between the words.
LETTERS = frozenset(string.ascii_lowercase + string.digits)


def valid_name(name: str) -> bool:
    """Whether name may be given to a window (without MARKER)."""
    if not name or len(name) > MAX_CHARS:
        return False
    words = name.split("-")
    if len(words) > MAX_WORDS:
        return False
    return all(word and LETTERS.issuperset(word) for word in words)


def mechanical_name(title: str) -> str | None:
    """The name title makes as it stands, or None if it has to be shortened.

    A title holding a letter or digit a name cannot hold is not cut down
    here: `café fix` would become `caf-fix`. Rewording is the model's job.
    """
    lowered = title.lower()
    if any(char.isalnum() and char not in LETTERS for char in lowered):
        return None
    name = "-".join("".join(char if char in LETTERS else " " for char in lowered).split())
    return name if valid_name(name) else None


CONFIG_FILE = pathlib.Path(__file__).with_name("tmux_window_name.json")


def _short_form(value: object) -> bool:
    """Whether value can stand in a window name: words of a-z and 0-9, dashes between."""
    return isinstance(value, str) and all(word and LETTERS.issuperset(word) for word in value.split("-"))


def _whole_word(pattern: str) -> re.Pattern:
    """pattern compiled to match whole words in any case; ValueError says why it cannot be."""
    if not pattern.strip():
        raise ValueError("no pattern")
    try:
        # On its own first: `a)|(?:b` would close the group below, and compile.
        re.compile(pattern)
        # A word ends at anything but a letter or a digit. `_` ends one, as it
        # does in a name: `tiny_tapeout_demo` is three words.
        compiled = re.compile(rf"(?<![^\W_])(?:{pattern})(?![^\W_])", re.IGNORECASE)
    except (re.error, RecursionError, OverflowError) as error:
        raise ValueError(f"not a usable regular expression: {error}") from None
    if compiled.search(""):
        raise ValueError("matches the empty string")
    return compiled


def load_abbreviations() -> dict[str, str]:
    """CONFIG_FILE's `abbreviations`: regular expression for a long form -> its short form.

    A missing file is no abbreviations. A file or an entry that cannot be
    used is left out and named on stderr; naming goes on without it.
    """
    try:
        content = CONFIG_FILE.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as error:
        sys.stderr.write(f"{CONFIG_FILE}: {error}\n")
        return {}
    try:
        entries = json.loads(content).get("abbreviations", {}).items()
    except (ValueError, AttributeError, RecursionError) as error:
        sys.stderr.write(f"{CONFIG_FILE}: not an object with an `abbreviations` object: {error!r}\n")
        return {}
    known = {}
    for pattern, short in entries:
        try:
            if not _short_form(short):
                raise ValueError(f"{short!r} is not words of a-z and 0-9 joined by dashes")
            _whole_word(pattern)
        except ValueError as error:
            sys.stderr.write(f"{CONFIG_FILE}: abbreviation {pattern!r} left out: {error}\n")
        else:
            known[pattern] = short
    return known


# How much of a title is searched for long forms. No name comes from further in.
MAX_SCAN_CHARS = 2000


def _next_match(compiled: re.Pattern, text: str, position: int) -> re.Match | None:
    """The first match at or after position that takes at least one character."""
    while position < len(text):
        match = compiled.search(text, position)
        if match is None or match.end() > match.start():
            return match
        # `(?<=-)` matches between two characters: taken as a match it would
        # be found again at the same place, for ever.
        position = match.start() + 1
    return None


def abbreviate(title: str, known: dict[str, str], limit: int | None = None) -> tuple[str, list[str]]:
    """(title with every known long form replaced by its short form, the short forms put in).

    The long forms are regular expressions, matched as whole words in any
    case. The title is gone through once, left to right: where two match at
    the same place the one listed first wins, and none sees another's output.

    With limit, the result is cut to that many characters, and a short form
    counts as put in only if all of it is within them.
    """
    scanned, rest = title[:MAX_SCAN_CHARS], title[MAX_SCAN_CHARS:]
    patterns = []  # [compiled, short form, its next match]
    for pattern, short in known.items():
        try:
            compiled = _whole_word(pattern)
        except ValueError:
            continue
        patterns.append([compiled, short, _next_match(compiled, scanned, 0)])
    pieces, used, position, length = [], set(), 0, 0
    while limit is None or length < limit:
        for entry in patterns:
            # Still the pattern's first match from here, unless it began in
            # what another pattern has since taken.
            if entry[2] is not None and entry[2].start() < position:
                entry[2] = _next_match(entry[0], scanned, position)
        found = [entry for entry in patterns if entry[2] is not None]
        if not found:
            break
        _, short, match = min(found, key=lambda entry: entry[2].start())
        pieces += [scanned[position : match.start()], short]
        length += match.start() - position + len(short)
        if limit is None or length <= limit:
            used.add(short)
        position = match.end()
    result = "".join(pieces) + scanned[position:] + rest
    return (result if limit is None else result[:limit]), sorted(used)


def ownable(window_name: str) -> bool:
    """Whether a window with this name is ours to rename."""
    return window_name in DEFAULT_NAMES or window_name.startswith(MARKER)


STATE_DIR_NAME = "claude-tmux-window-name"
TMUX_TIMEOUT = 1.0


def state_dir() -> pathlib.Path | None:
    """Our directory in $XDG_RUNTIME_DIR, or None when there is nowhere to keep state."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return None
    path = pathlib.Path(runtime) / STATE_DIR_NAME
    try:
        path.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        return None
    return path


def pane_key() -> str | None:
    """`<tmux server pid>-<pane number>`: this pane, on this tmux server."""
    # $TMUX is `socket path,server pid,session id`; $TMUX_PANE is `%<number>`.
    fields = os.environ.get("TMUX", "").split(",")
    pane = os.environ.get("TMUX_PANE", "")
    if len(fields) < 2 or not fields[-2].isdigit():
        return None
    if not pane.startswith("%") or not pane[1:].isdigit():
        return None
    return f"{fields[-2]}-{pane[1:]}"


def _read(path: pathlib.Path) -> str | None:
    try:
        # Bytes, not text: read as text, a \r in a title comes back as \n
        # and the title never again equals the one Claude Code sends.
        return path.read_bytes().decode("utf-8")
    except (OSError, ValueError):
        return None


def _write(path: pathlib.Path, text: str) -> None:
    """Replace path's content in one step, leaving nothing behind on failure."""
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_bytes(text.encode("utf-8"))
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _title_file(key: str) -> pathlib.Path | None:
    directory = state_dir()
    return directory / f"{key}.title" if directory else None


def read_title(key: str) -> str | None:
    """The last title handled for this pane."""
    path = _title_file(key)
    return None if path is None else _read(path)


def write_title(key: str, title: str) -> None:
    path = _title_file(key)
    if path is not None:
        _write(path, title)


def _tmux(*args: str) -> str | None:
    """A tmux command's output, or None if it failed. The server is the one in $TMUX."""
    try:
        result = subprocess.run(
            ["tmux", *args],
            capture_output=True,
            text=True,
            timeout=TMUX_TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def window_name(pane: str) -> str | None:
    """The name of the window holding pane, or None if tmux cannot say."""
    output = _tmux("display-message", "-p", "-t", pane, "#{window_name}")
    return None if output is None else output.rstrip("\n")


def apply_name(pane: str, name: str) -> bool:
    """Name pane's window MARKER + name, if the window is ours to rename."""
    current = window_name(pane)
    if current is None or not ownable(current):
        return False
    if current != MARKER + name:
        _tmux("rename-window", "-t", pane, MARKER + name)
    return True


def start_worker(key: str, pane: str) -> None:
    """Ask the model for a name in a process that outlives this one.

    Claude Code cancels a status line command that is still running when the
    next refresh starts, so the worker gets a session of its own. It reads
    the title from the state file: a title may hold a NUL, or be longer than
    an argument can be.
    """
    directory = state_dir()
    if directory is None:
        return
    with open(directory / "worker.log", "ab") as log:
        subprocess.Popen(
            [sys.executable, __file__, "--worker", key, pane],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
        )


def update(session: object) -> None:
    """Bring the window's name in line with the session's title, if it changed."""
    title = session.get("session_name") if isinstance(session, dict) else None
    if not title or not isinstance(title, str):
        return
    try:
        title.encode("utf-8")
    except UnicodeEncodeError:
        return  # A lone surrogate, which JSON allows and no file or pipe can carry.
    key = pane_key()
    if key is None or state_dir() is None:
        return
    if read_title(key) == title:
        return
    pane = os.environ["TMUX_PANE"]
    try:
        short = abbreviate(title, load_abbreviations())[0]
    except Exception:
        # Whatever is wrong with the abbreviations, the title is still handled
        # and recorded, so it is reported once and not on every refresh.
        traceback.print_exc()
        short = title
    name = mechanical_name(short)
    if name is not None:
        # Recorded after: a refresh cancelled part way through tries again.
        apply_name(pane, name)
        write_title(key, title)
        return
    # Recorded before anything is started: if the state cannot be written,
    # this raises here and no refresh ever starts a worker it cannot remember.
    write_title(key, title)
    if any(char.isalnum() for char in title) and ownable(window_name(pane) or ""):
        start_worker(key, pane)


MODEL_TIMEOUT = 60.0
# The model is told TARGET_CHARS, not MAX_CHARS: it cannot count and overshoots
# by a character or two. Asked for 12 or fewer it met 12 for 13 of 17 real
# titles; asked for 10 it met 12 for 15 of 17. Without the examples and the
# abbreviations it met 12 for none of them.
PROMPT = f"""\
You name tmux windows. Given a session title, reply with a window name and nothing else.

Rules: only the letters a-z and digits, lowercase, no dots or other characters; one to \
{MAX_WORDS} words joined by dashes; {TARGET_CHARS} characters at most \
in total, dashes included. Two short words usually beat three. Keep the most distinctive words, \
drop generic ones (fix, error, project, extension, research) unless there is room, and abbreviate \
hard like a sysadmin would: cfg, doc, ext, yt, gh, cr, db, net, mech, dims.

Examples of good names: ws-gst, tt-vga-cap, z2m-mqtt, rpi-boot, kdump, dns-fix, bitly-fix, \
yt-tracker, poe-dims, apt-503.

Count the characters before replying. If the name is over {TARGET_CHARS}, shorten it again."""
# No plugins, hooks, MCP servers, tools or saved session: a few hundred tokens a call.
MODEL_COMMAND = [
    "claude",
    "-p",
    "--safe-mode",
    "--model",
    "haiku",
    "--tools",
    "",
    "--strict-mcp-config",
    "--no-session-persistence",
    "--disable-slash-commands",
    "--system-prompt",
    PROMPT,
]


def _last_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[-1].strip() if lines else ""


def clean_reply(text: str) -> str | None:
    """The name in a model reply, or None if the reply is not a usable name.

    The reply's last line is taken as its answer: the model sometimes gives a
    name, notices it is too long and gives another.
    """
    name = _last_line(text).strip("`\"'").removeprefix(MARKER)
    return name if valid_name(name) else None


# How much of an unusable reply is sent back.
QUOTED_REPLY_CHARS = 40


def second_ask(title: str, reply: str) -> str:
    """What to send the model after reply, which was not a usable name for title."""
    answer = _last_line(reply)
    return (
        f"{title}\n\n"
        f"You answered `{answer[:QUOTED_REPLY_CHARS]}`, which is {len(answer)} characters. "
        f"The name must be {TARGET_CHARS} characters or fewer, only a-z, 0-9 and dashes, at most "
        f"{MAX_WORDS} words. Reply with a shorter name for the title above and nothing else."
    )


def ask_model(text: str) -> str | None:
    """The model's reply to text (a title), or None if it could not be asked."""
    try:
        # The title goes in on stdin: as an argument, one starting with `-`
        # would be read as an option.
        result = subprocess.run(
            MODEL_COMMAND,
            input=text,
            capture_output=True,
            text=True,
            timeout=MODEL_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        return None
    return result.stdout


CACHE_DIR = ("cache", "tmux-window-name")


def cache_dir() -> pathlib.Path:
    """Where the model's names are kept: in the Claude directory, which outlives a reboot."""
    claude = os.environ.get("CLAUDE_CONFIG_DIR")
    base = pathlib.Path(claude) if claude else pathlib.Path.home() / ".claude"
    return base.joinpath(*CACHE_DIR)


def _name_file(title: str) -> pathlib.Path | None:
    directory = cache_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    # The rules are part of the key: an answer given under one limit or
    # prompt, a refusal included, says nothing under another.
    rules = f"{MAX_WORDS}\0{MAX_CHARS}\0{PROMPT}\0{title}"
    return directory / f"name-{hashlib.sha256(rules.encode('utf-8')).hexdigest()[:16]}"


def cached_name(title: str) -> tuple[bool, str | None]:
    """(whether the model has answered for title, the name; None if its answer was refused)."""
    path = _name_file(title)
    if path is None:
        return False, None
    name = _read(path)
    if name is None:
        return False, None
    return True, name if valid_name(name) else None


def cache_name(title: str, name: str | None) -> None:
    path = _name_file(title)
    if path is not None:
        _write(path, name or "")


def model_name(title: str) -> tuple[bool, str | None]:
    """(whether the model answered, its name for title; None if it gave no usable one).

    It cannot count, so about a third of first answers are a few characters
    over. Those are sent back once with their real length.
    """
    reply = ask_model(title)
    if reply is None:
        return False, None
    name = clean_reply(reply)
    if name is None:
        reply = ask_model(second_ask(title, reply))
        if reply is None:
            return False, None
        name = clean_reply(reply)
    return True, name


# How much of a title the model is sent, and so what its answer is cached by.
MAX_TITLE_CHARS = 200


def question(title: str) -> str:
    """What the model is asked about title: its start, with the known abbreviations in."""
    try:
        asked, used = abbreviate(title, load_abbreviations(), MAX_TITLE_CHARS)
    except Exception:
        traceback.print_exc()  # To worker.log.
        asked, used = title[:MAX_TITLE_CHARS], []
    if used:
        # Otherwise it spells them out again, or shortens them further.
        kept = ", ".join(f"`{abbreviation}`" for abbreviation in used)
        asked += f"\n\n(Established short names, keep them exactly as written: {kept}.)"
    return asked


def worker(key: str, pane: str) -> int:
    """Get a name for the pane's recorded title from the model and give it to its window."""
    title = read_title(key)
    if not title:
        return 0
    asked = question(title)
    answered, name = cached_name(asked)
    if not answered:
        answered, name = model_name(asked)
        if not answered:
            return 0  # Not cached: a later session with this title asks again.
        try:
            cache_name(asked, name)
        except OSError:
            traceback.print_exc()  # To worker.log; the name is still good.
    if name is None:
        return 0  # No usable name: the window stays as it is.
    if read_title(key) != title:
        return 0  # The session has been retitled since; that title has its own worker.
    apply_name(pane, name)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[0] != "--worker":
        sys.stderr.write("usage: tmux_window_name.py --worker KEY PANE\n")
        return 2
    return worker(argv[1], argv[2])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
