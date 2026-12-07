#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Link this repository's Claude Code configuration into ~/.claude.

    uv run --no-project install.py            # show what would be done
    uv run --no-project install.py --apply    # do it
    uv run --no-project install.py --check    # exit 0 only if nothing to do

~/.claude is a real directory that Claude Code owns and fills with its own
state (transcripts, plugins, caches, credentials). Only the files named in
LINKS are symlinks from there into this checkout, so the checkout holds
nothing but tracked files.

Until December 2026 it was the other way round: ~/.claude was a symlink to the
checkout, and all of Claude Code's state lived among the tracked files. Run on
such a machine, this script migrates: it moves every untracked top-level entry
of the checkout into a new ~/.claude directory, swaps that in for the symlink,
then makes the links. Claude Code sessions may be running: they are frozen
for the move, which takes milliseconds, and thawed after it (see `frozen`).

It never overwrites: a file already in ~/.claude that differs from the
repository's copy is reported and left alone, and the exit status is 1.
"""

import argparse
import contextlib
import filecmp
import os
import pathlib
import subprocess
import sys
import time

REPO = pathlib.Path(__file__).resolve().parent

# (path under ~/.claude, path in this repository).
LINKS = [
    # User settings. Claude Code writes to this file itself (/model, /config,
    # plugin toggles); it writes through the link, so those changes show up
    # in `git status` here. Checked with Claude Code 2.1.337.
    ("settings.json", "settings.json"),
    # Instructions loaded into every session in every project. This is
    # deliberately not the repository's own CLAUDE.md, which describes this
    # repository and should load only when working in it.
    ("CLAUDE.md", "home/CLAUDE.md"),
    # settings.json's statusLine runs ~/.claude/bin/statusline-email.py.
    ("bin/statusline-email.py", "bin/statusline-email.py"),
]

# Untracked top-level entries that belong to the checkout and stay in it when
# migrating. Everything else untracked is Claude Code's and moves.
KEEP = {
    ".git",
    ".claude",  # project settings for this repository, EnterWorktree worktrees
    ".worktrees",  # git worktrees for feature branches
    ".tmp",  # scratch directory of the tests
    "tmp",  # scratch directory of sessions working on this repository
    ".ruff_cache",
    "__pycache__",  # bytecode of install.py itself, when something imports it
}

STAGING_NAME = ".claude.migrating"

PROC = pathlib.Path("/proc")
CGROUP_ROOT = pathlib.Path("/sys/fs/cgroup")
# How long to wait for the kernel to report every cgroup frozen.
FREEZE_TIMEOUT = 10.0


class Refused(Exception):
    """The requested change is not safe to make; nothing was changed."""


def tracked_top_level(repo):
    """First path component of every tracked file in `repo`."""
    out = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z"],
        check=True,
        capture_output=True,
    ).stdout
    return {
        os.fsdecode(name).split("/", 1)[0] for name in out.split(b"\0") if name
    }


def runtime_entries(repo):
    """Top-level entries of `repo` that are Claude Code's state, sorted."""
    tracked = tracked_top_level(repo)
    return sorted(
        name
        for name in os.listdir(repo)
        if name not in tracked and name not in KEEP
    )


def links_into(directory, repo):
    """Symlinks directly inside `directory` that resolve to inside `repo`.

    These were made by hand with relative targets (for example
    skills/creating-google-sheets -> ../marketplace/...), so they break when
    `directory` moves out of the checkout.
    """
    if not directory.is_dir() or directory.is_symlink():
        return []
    repo = repo.resolve()
    found = []
    for entry in sorted(directory.iterdir()):
        if entry.is_symlink():
            target = entry.resolve()
            if target == repo or repo in target.parents:
                found.append(entry)
    return found


def running_claude_pids():
    """PIDs of this user's running `claude` processes (Linux /proc)."""
    pids = []
    uid = os.getuid()
    for proc in pathlib.Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            if (proc / "comm").read_text().strip() == "claude":
                pids.append(int(proc.name))
        except OSError:
            continue  # the process exited while we were looking
    return sorted(pids)


def cgroup_of(pid, proc=PROC):
    """The cgroup v2 path of `pid` ("/user.slice/..."), or None.

    None means the process has gone, or the host has no unified hierarchy.
    """
    try:
        text = (proc / str(pid) / "cgroup").read_text()
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("0::"):
            return line[3:]
    return None


def is_frozen(directory):
    """Whether the kernel reports the cgroup at `directory` as frozen."""
    try:
        events = (directory / "cgroup.events").read_text()
    except OSError:
        return False
    return "frozen 1" in events.splitlines()


@contextlib.contextmanager
def frozen(
    pids,
    say=print,
    proc=PROC,
    root=CGROUP_ROOT,
    own_pid=None,
    timeout=FREEZE_TIMEOUT,
):
    """Freeze the cgroups of `pids` for the length of the `with` block.

    This is the cgroup v2 freezer, not SIGSTOP. A stopped process is reported
    to its parent: bash prints "Stopped" and takes the terminal back, and tmux
    sends SIGCONT to a stopped pane straight away. A frozen cgroup is reported
    to nobody, and it holds the session's children (hooks, the status line,
    MCP servers) as well, which write into ~/.claude too.

    Claude Code sessions are each in a scope of their own (claude-profile's
    run-*.scope, tmux's tmux-spawn-*.scope), which the user may freeze. Raises
    Refused, with nothing frozen, when a session's cgroup cannot be frozen or
    is the one this process runs in: freezing that would freeze the migration.
    """
    groups = {}
    for pid in pids:
        group = cgroup_of(pid, proc)
        if group is None:
            if (proc / str(pid)).exists():
                raise Refused(
                    f"claude (pid {pid}) is running and has no cgroup v2 "
                    "path, so it cannot be frozen for the move; exit every "
                    "Claude Code session and run this again"
                )
            continue  # it exited since it was listed
        groups.setdefault(group, []).append(pid)

    own = cgroup_of(os.getpid() if own_pid is None else own_pid, proc)
    for group, members in sorted(groups.items()):
        names = " ".join(map(str, members))
        if own is not None and (own == group or own.startswith(group.rstrip("/") + "/")):
            raise Refused(
                f"this command runs in the same cgroup ({group}) as claude "
                f"(pids {names}), so freezing that session would freeze the "
                "move. Run it in a scope of its own:\n"
                "  systemd-run --user --scope --quiet -- "
                f"{REPO / 'install.py'} --apply"
            )
        control = root / group.lstrip("/") / "cgroup.freeze"
        if group == "/" or not os.access(control, os.W_OK):
            raise Refused(
                f"claude (pids {names}) is running in the cgroup {group}, "
                "which you may not freeze; exit those sessions and run this "
                "again"
            )

    thaw = []
    try:
        for group in sorted(groups):
            directory = root / group.lstrip("/")
            thaw.append(directory)
            (directory / "cgroup.freeze").write_text("1")
        deadline = time.monotonic() + timeout
        while not all(is_frozen(directory) for directory in thaw):
            if time.monotonic() > deadline:
                raise Refused(
                    f"the cgroups of the running claude sessions were not "
                    f"frozen within {timeout:g} s; nothing was moved"
                )
            time.sleep(0.01)
        if thaw:
            say(
                f"  froze {len(thaw)} cgroup(s) holding "
                f"{sum(map(len, groups.values()))} claude process(es)"
            )
        yield
    finally:
        failed = []
        for directory in thaw:
            try:
                (directory / "cgroup.freeze").write_text("0")
            except FileNotFoundError:
                pass  # the session ended; its cgroup went with it
            except OSError as exc:
                failed.append(f"{directory}: {exc}")
        if failed:
            # Loud, and not an exception: one raised here would hide the one
            # that is already on its way out of the block.
            print(
                "install.py: COULD NOT THAW, the sessions there stay frozen "
                "until you write 0 to cgroup.freeze in:\n  "
                + "\n  ".join(failed),
                file=sys.stderr,
            )
        elif thaw:
            say(f"  thawed {len(thaw)} cgroup(s)")


def state_of(claude_dir, repo):
    """One of 'absent', 'directory', 'legacy' (symlink to this checkout)."""
    if claude_dir.is_symlink():
        if claude_dir.resolve() == repo.resolve():
            return "legacy"
        raise Refused(
            f"{claude_dir} is a symlink to {os.readlink(claude_dir)}, not to "
            f"{repo}; not touching it"
        )
    if not claude_dir.exists():
        return "absent"
    if claude_dir.is_dir():
        return "directory"
    raise Refused(f"{claude_dir} exists and is not a directory")


def migrate(
    claude_dir, repo, apply, say, pids=running_claude_pids, pause=frozen
):
    """Turn ~/.claude from a symlink to the checkout into a real directory.

    Running sessions are frozen (`pause`) for the move. They reach their files
    as ~/.claude/..., which names the same files afterwards, and a file one
    has open stays open across a rename.
    """
    staging = claude_dir.with_name(STAGING_NAME)
    entries = runtime_entries(repo)
    stale = links_into(repo / "skills", repo)

    say(f"migrate: {claude_dir} is a symlink to the checkout")
    say(f"  make a real directory and move {len(entries)} entries into it:")
    for name in entries:
        say(f"    {name}")
    for link in stale:
        say(
            f"  remove {link.relative_to(repo)} -> {os.readlink(link)} "
            "(a relative link into the checkout; the plugin provides it)"
        )

    if staging.exists() or staging.is_symlink():
        raise Refused(
            f"{staging} is left over from an interrupted run; look at it and "
            "move its contents back into the checkout, or remove it"
        )
    if os.stat(claude_dir.parent).st_dev != os.stat(repo).st_dev:
        raise Refused(
            f"{claude_dir.parent} and {repo} are on different filesystems, so "
            "the move would be a copy of several gigabytes; do it by hand"
        )
    if not apply:
        running = pids()
        if running:
            say(
                f"  note: {len(running)} claude process(es) are running; "
                "--apply freezes them for the move and thaws them after it"
            )
        return

    with pause(pids(), say=say):
        staging.mkdir(mode=0o700)
        moved = []
        try:
            for name in entries:
                os.rename(repo / name, staging / name)
                moved.append(name)
        except BaseException:
            # Put back what was moved, so the old layout still works.
            for name in reversed(moved):
                os.rename(staging / name, repo / name)
            staging.rmdir()
            raise
        # Only now, with nothing left that can fail and be rolled back.
        for link in stale:
            (staging / link.relative_to(repo)).unlink()
        claude_dir.unlink()
        os.rename(staging, claude_dir)
    say(f"  moved {len(moved)} entries; {claude_dir} is now a directory")


def linked_parent(path):
    """The nearest directory above `path` that is a symlink, else `path`."""
    for parent in path.parents:
        if parent.is_symlink():
            return parent
    return path


def link(claude_dir, repo, apply, say):
    """Make the LINKS. Returns the number of conflicts left alone."""
    conflicts = 0
    for name, source in LINKS:
        dst = claude_dir / name
        target = repo / source
        if not target.exists():
            raise Refused(f"{target} is missing from the checkout")
        if dst.is_symlink():
            if dst.resolve() == target.resolve():
                say(f"ok:       {dst} -> {target}")
            else:
                say(
                    f"CONFLICT: {dst} is a link to {os.readlink(dst)}, "
                    f"not {target}; left alone"
                )
                conflicts += 1
            continue
        if dst.exists() and dst.resolve() == target.resolve():
            # Not a link itself, yet the same file: a directory above it is a
            # link into the checkout (~/.claude/bin -> <checkout>/bin, made by
            # hand). Unlinking it would delete the checkout's own file.
            say(
                f"CONFLICT: {dst} is {target} itself, reached through "
                f"{linked_parent(dst)}, a link into the checkout; remove "
                "that link and run this again"
            )
            conflicts += 1
            continue
        if dst.exists():
            same = dst.is_file() and filecmp.cmp(dst, target, shallow=False)
            if not same:
                say(
                    f"CONFLICT: {dst} exists and differs from {target}; "
                    "left alone. Merge it into the repository's copy and "
                    "delete it, then run this again"
                )
                conflicts += 1
                continue
            say(f"replace:  {dst} (identical copy) with a link to {target}")
            if apply:
                dst.unlink()
        else:
            say(f"link:     {dst} -> {target}")
        if apply:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(target)
    return conflicts


def install(
    home, repo, apply, say=print, pids=running_claude_pids, pause=frozen
):
    """Bring `home`/.claude to the linked layout. Returns the exit status."""
    claude_dir = home / ".claude"
    state = state_of(claude_dir, repo)
    if state == "legacy":
        migrate(claude_dir, repo, apply, say, pids, pause)
        if not apply:
            # The checkout still stands in for ~/.claude, so every link
            # target looks like it is already in place. Say what will happen
            # instead of reporting conflicts that the migration removes.
            for name, source in LINKS:
                say(f"link:     {claude_dir / name} -> {repo / source}")
            return 0
    elif state == "absent":
        say(f"create:   {claude_dir}")
        if apply:
            claude_dir.mkdir(mode=0o700)
        else:
            for name, source in LINKS:
                say(f"link:     {claude_dir / name} -> {repo / source}")
            return 0
    conflicts = link(claude_dir, repo, apply, say)
    return 1 if conflicts else 0


def check(home, repo, say=print, pids=running_claude_pids):
    """Report what is not yet in place. Returns 0 if nothing is, else 1."""
    lines = []
    install(home, repo, False, say=lines.append, pids=pids)
    todo = [line for line in lines if not line.startswith("ok:")]
    for line in todo:
        say(line)
    return 1 if todo else 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply",
        action="store_true",
        help="make the changes (default: only print them)",
    )
    mode.add_argument(
        "--check",
        action="store_true",
        help="print what is not in place; exit 0 only if everything is",
    )
    parser.add_argument(
        "--home",
        type=pathlib.Path,
        default=pathlib.Path.home(),
        help="home directory to install into (default: yours)",
    )
    args = parser.parse_args(argv)
    try:
        if args.check:
            return check(args.home, REPO)
        status = install(args.home, REPO, args.apply)
    except Refused as exc:
        print(f"install.py: refused: {exc}", file=sys.stderr)
        return 2
    if not args.apply:
        print("\nNothing was changed. Run again with --apply to do it.")
    return status


if __name__ == "__main__":
    sys.exit(main())
