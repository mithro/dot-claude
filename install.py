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
then makes the links. It refuses to migrate while a `claude` process is
running, because those processes hold paths into the old layout.

It never overwrites: a file already in ~/.claude that differs from the
repository's copy is reported and left alone, and the exit status is 1.
"""

import argparse
import filecmp
import os
import pathlib
import subprocess
import sys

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


def migrate(claude_dir, repo, apply, say, pids=running_claude_pids):
    """Turn ~/.claude from a symlink to the checkout into a real directory."""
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
                "--apply will refuse until they have exited"
            )
        return
    running = pids()
    if running:
        raise Refused(
            "claude is running (pids "
            + " ".join(map(str, running))
            + "); exit every Claude Code session and run this from a plain "
            "shell"
        )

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


def install(home, repo, apply, say=print, pids=running_claude_pids):
    """Bring `home`/.claude to the linked layout. Returns the exit status."""
    claude_dir = home / ".claude"
    state = state_of(claude_dir, repo)
    if state == "legacy":
        migrate(claude_dir, repo, apply, say, pids)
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
