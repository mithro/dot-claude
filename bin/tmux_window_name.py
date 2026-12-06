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

The last title handled for each pane is kept in $XDG_RUNTIME_DIR, so a refresh
with an unchanged title costs one small file read and runs nothing.

stdlib only: this runs inside the status line, on every refresh.
"""

import hashlib
import os
import pathlib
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
        # surrogatepass: a title is whatever JSON held, valid Unicode or not.
        return path.read_text(encoding="utf-8", errors="surrogatepass")
    except (OSError, ValueError):
        return None


def _write(path: pathlib.Path, text: str) -> None:
    """Replace path's content in one step, leaving nothing behind on failure."""
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8", errors="surrogatepass")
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


def start_worker(key: str, pane: str, title: str) -> None:
    """Ask the model for a name in a process that outlives this one.

    Claude Code cancels a status line command that is still running when the
    next refresh starts, so the worker gets a session of its own.
    """
    directory = state_dir()
    if directory is None:
        return
    with open(directory / "worker.log", "ab") as log:
        subprocess.Popen(
            [sys.executable, __file__, "--worker", key, pane, title],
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
    key = pane_key()
    if key is None or state_dir() is None:
        return
    if read_title(key) == title:
        return
    # Recorded before anything is started: if the state cannot be written,
    # this raises here and no refresh ever starts a worker it cannot remember.
    write_title(key, title)
    pane = os.environ["TMUX_PANE"]
    slug = slugify(title)
    if fits(slug):
        apply_name(pane, slug)
    elif slug and ownable(window_name(pane) or ""):
        start_worker(key, pane, title)


MODEL_TIMEOUT = 60.0
# The model is told TARGET_CHARS, not MAX_CHARS: it cannot count and overshoots
# by a character or two. Asked for 12 or fewer it met 12 for 13 of 17 real
# titles; asked for 10 it met 12 for 15 of 17. Without the examples and the
# abbreviations it met 12 for none of them.
PROMPT = f"""\
You name tmux windows. Given a session title, reply with a window name and nothing else.

Rules: lowercase; one to {MAX_WORDS} words joined by dashes; {TARGET_CHARS} characters at most \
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


def clean_reply(text: str) -> str | None:
    """The name in a model reply, or None if the reply is not a usable name."""
    name = text.strip().strip("`\"'").removeprefix(MARKER)
    return name if valid_name(name) else None


def ask_model(title: str) -> str | None:
    """The model's reply for title, or None if it could not be asked."""
    try:
        # The title goes in on stdin: as an argument, one starting with `-`
        # would be read as an option.
        result = subprocess.run(
            MODEL_COMMAND,
            input=title,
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


def _name_file(title: str) -> pathlib.Path | None:
    directory = state_dir()
    if directory is None:
        return None
    return directory / f"name-{hashlib.sha256(title.encode('utf-8')).hexdigest()[:16]}"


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


def worker(key: str, pane: str, title: str) -> int:
    """Get a name for title from the model and give it to pane's window."""
    answered, name = cached_name(title)
    if not answered:
        reply = ask_model(title)
        if reply is None:
            return 0  # Not cached: a later session with this title asks again.
        name = clean_reply(reply)
        try:
            cache_name(title, name)
        except OSError:
            traceback.print_exc()  # To worker.log; the name is still good.
    if name is None:
        return 0  # No usable name: the window stays as it is.
    if read_title(key) != title:
        return 0  # The session has been retitled since; that title has its own worker.
    apply_name(pane, name)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[0] != "--worker":
        sys.stderr.write("usage: tmux_window_name.py --worker KEY PANE TITLE\n")
        return 2
    return worker(argv[1], argv[2], argv[3])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
