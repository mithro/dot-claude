#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Tests for install.py.

    uv run --no-project test_install.py

Each test builds a throwaway home directory and a throwaway git checkout
under the repository's .tmp/ (gitignored), never /tmp.
"""

import contextlib
import importlib.util
import os
import pathlib
import subprocess
import tempfile
import shutil
import sys
import time
import unittest

# Importing install.py below would otherwise leave a __pycache__ at the top of
# the checkout.
sys.dont_write_bytecode = True

ROOT = pathlib.Path(__file__).resolve().parent
TMP_ROOT = ROOT / ".tmp"

spec = importlib.util.spec_from_file_location("install", ROOT / "install.py")
install = importlib.util.module_from_spec(spec)
spec.loader.exec_module(install)


def no_claude():
    return []


class InstallTestCase(unittest.TestCase):
    def setUp(self):
        TMP_ROOT.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix="test_install_")
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name) / "home"
        self.repo = self.home / "github" / "dot-claude"
        self.repo.mkdir(parents=True)
        # A checkout with every link source tracked.
        for _, source in install.LINKS:
            path = self.repo / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"tracked {source}\n")
        (self.repo / "marketplace" / "p" / "skills" / "s").mkdir(parents=True)
        (self.repo / "marketplace" / "p" / "skills" / "s" / "SKILL.md").write_text("x\n")
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
        self.claude = self.home / ".claude"
        self.lines = []

    def run_install(self, apply=True, pids=no_claude, pause=None):
        return install.install(
            self.home,
            self.repo,
            apply,
            say=self.lines.append,
            pids=pids,
            pause=pause or install.frozen,
        )

    def make_legacy(self):
        """~/.claude -> checkout, with Claude Code state among the files."""
        self.claude.symlink_to(self.repo)
        (self.repo / "projects" / "p1").mkdir(parents=True)
        (self.repo / "projects" / "p1" / "t.jsonl").write_text("transcript\n")
        (self.repo / "history.jsonl").write_text("history\n")
        (self.repo / ".credentials.json").write_text("secret\n")
        (self.repo / "skills" / "synced" / "a").mkdir(parents=True)
        (self.repo / "skills" / "synced" / "a" / "SKILL.md").write_text("s\n")
        (self.repo / "skills" / "s").symlink_to("../marketplace/p/skills/s")
        # Things that belong to the checkout although git does not track them.
        (self.repo / ".worktrees" / "w").mkdir(parents=True)
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.local.json").write_text("{}\n")
        (self.repo / "bin" / "__pycache__").mkdir()
        (self.repo / "__pycache__").mkdir()

    def assert_linked(self):
        for name, source in install.LINKS:
            dst = self.claude / name
            self.assertTrue(dst.is_symlink(), name)
            self.assertEqual(dst.resolve(), (self.repo / source).resolve())
            self.assertEqual(dst.read_text(), f"tracked {source}\n")


class FreshMachineTest(InstallTestCase):
    def test_creates_directory_and_links(self):
        self.assertEqual(self.run_install(), 0)
        self.assertTrue(self.claude.is_dir())
        self.assertFalse(self.claude.is_symlink())
        self.assert_linked()

    def test_dry_run_changes_nothing(self):
        self.assertEqual(self.run_install(apply=False), 0)
        self.assertFalse(self.claude.exists())
        self.assertTrue(any(line.startswith("link:") for line in self.lines))

    def test_second_run_is_a_no_op(self):
        self.run_install()
        self.lines.clear()
        self.assertEqual(self.run_install(), 0)
        self.assertTrue(all(line.startswith("ok:") for line in self.lines), self.lines)
        self.assert_linked()


class ExistingDirectoryTest(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.claude.mkdir()

    def test_identical_copy_becomes_a_link(self):
        (self.claude / "settings.json").write_text("tracked settings.json\n")
        self.assertEqual(self.run_install(), 0)
        self.assert_linked()

    def test_differing_file_is_left_alone(self):
        (self.claude / "settings.json").write_text("mine\n")
        self.assertEqual(self.run_install(), 1)
        self.assertFalse((self.claude / "settings.json").is_symlink())
        self.assertEqual((self.claude / "settings.json").read_text(), "mine\n")
        self.assertEqual((self.repo / "settings.json").read_text(), "tracked settings.json\n")
        # The other links are still made.
        self.assertTrue((self.claude / "CLAUDE.md").is_symlink())
        self.assertTrue(any("CONFLICT" in line for line in self.lines))

    def test_link_to_somewhere_else_is_left_alone(self):
        other = self.home / "other-settings.json"
        other.write_text("other\n")
        (self.claude / "settings.json").symlink_to(other)
        self.assertEqual(self.run_install(), 1)
        self.assertEqual((self.claude / "settings.json").resolve(), other.resolve())

    def test_directory_linked_into_the_checkout_is_a_conflict(self):
        # ~/.claude/bin -> <checkout>/bin: the status line script there is the
        # checkout's own file, and must not be unlinked as an identical copy.
        (self.claude / "bin").symlink_to(self.repo / "bin")
        source = self.repo / "bin" / "statusline-email.py"
        self.assertEqual(self.run_install(), 1)
        self.assertTrue(source.is_file())
        self.assertFalse(source.is_symlink())
        self.assertEqual(source.read_text(), "tracked bin/statusline-email.py\n")
        self.assertTrue(
            any("CONFLICT" in l and str(self.claude / "bin") in l for l in self.lines)
        )
        # The other links are still made.
        self.assertTrue((self.claude / "settings.json").is_symlink())

    def test_directory_in_the_way_is_a_conflict(self):
        (self.claude / "CLAUDE.md").mkdir()
        self.assertEqual(self.run_install(), 1)
        self.assertTrue((self.claude / "CLAUDE.md").is_dir())

    def test_existing_state_is_untouched(self):
        (self.claude / "projects").mkdir()
        (self.claude / "projects" / "t.jsonl").write_text("keep\n")
        self.assertEqual(self.run_install(), 0)
        self.assertEqual((self.claude / "projects" / "t.jsonl").read_text(), "keep\n")

    def test_missing_source_is_refused(self):
        (self.repo / "home" / "CLAUDE.md").unlink()
        with self.assertRaises(install.Refused):
            self.run_install()


class MigrationTest(InstallTestCase):
    def setUp(self):
        super().setUp()
        self.make_legacy()

    def test_moves_state_out_and_links(self):
        self.assertEqual(self.run_install(), 0)
        self.assertTrue(self.claude.is_dir())
        self.assertFalse(self.claude.is_symlink())
        # Claude Code's state is in ~/.claude and gone from the checkout.
        self.assertEqual((self.claude / "projects" / "p1" / "t.jsonl").read_text(), "transcript\n")
        self.assertEqual((self.claude / "history.jsonl").read_text(), "history\n")
        self.assertEqual((self.claude / ".credentials.json").read_text(), "secret\n")
        self.assertTrue((self.claude / "skills" / "synced" / "a" / "SKILL.md").exists())
        for name in ("projects", "history.jsonl", ".credentials.json", "skills"):
            self.assertFalse((self.repo / name).exists(), name)
        # The checkout keeps its own files, tracked or not.
        for name in (".git", ".worktrees/w", ".claude/settings.local.json",
                     "bin/__pycache__", "__pycache__",
                     "marketplace/p/skills/s/SKILL.md",
                     "settings.json", "home/CLAUDE.md"):
            self.assertTrue((self.repo / name).exists(), name)
        self.assertFalse((self.claude / ".git").exists())
        self.assertFalse((self.claude / "marketplace").exists())
        self.assert_linked()
        self.assertFalse((self.home / install.STAGING_NAME).exists())

    def test_checkout_is_clean_afterwards(self):
        self.run_install()
        status = subprocess.run(
            ["git", "-C", str(self.repo), "status", "--porcelain"],
            check=True, capture_output=True, text=True,
        ).stdout
        self.assertEqual(status, "")

    def test_relative_skill_link_into_checkout_is_dropped(self):
        self.run_install()
        self.assertFalse((self.claude / "skills" / "s").is_symlink())
        self.assertFalse((self.claude / "skills" / "s").exists())
        self.assertTrue(any("skills/s" in line for line in self.lines))

    def test_dry_run_changes_nothing(self):
        self.assertEqual(self.run_install(apply=False), 0)
        self.assertTrue(self.claude.is_symlink())
        self.assertTrue((self.repo / "projects" / "p1" / "t.jsonl").exists())
        self.assertTrue((self.repo / "skills" / "s").is_symlink())
        self.assertFalse((self.home / install.STAGING_NAME).exists())
        listed = "\n".join(self.lines)
        for name in ("projects", "history.jsonl", ".credentials.json", "skills"):
            self.assertIn(f"    {name}", listed)
        for name in (".git", ".worktrees", ".claude\n", "marketplace", "settings.json\n"):
            self.assertNotIn(f"    {name}", listed + "\n")

    def test_dry_run_notes_running_claude(self):
        self.run_install(apply=False, pids=lambda: [41, 42])
        self.assertTrue(any("2 claude process" in line for line in self.lines))

    def test_running_claude_is_paused_for_the_move(self):
        seen = []

        @contextlib.contextmanager
        def pause(pids, say):
            # Entered before anything moves, left after the swap.
            seen.append(("in", list(pids), self.claude.is_symlink(),
                         (self.repo / "projects").exists()))
            yield
            seen.append(("out", self.claude.is_symlink(),
                         (self.claude / "projects").exists()))

        self.assertEqual(self.run_install(pids=lambda: [4242], pause=pause), 0)
        self.assertEqual(
            seen, [("in", [4242], True, True), ("out", False, True)]
        )
        self.assert_linked()

    def test_nothing_moves_when_the_pause_is_refused(self):
        @contextlib.contextmanager
        def pause(pids, say):
            raise install.Refused("cannot freeze 4242")
            yield

        with self.assertRaises(install.Refused) as caught:
            self.run_install(pids=lambda: [4242], pause=pause)
        self.assertIn("4242", str(caught.exception))
        self.assertTrue(self.claude.is_symlink())
        self.assertTrue((self.repo / "projects").exists())
        self.assertTrue((self.repo / "skills" / "s").is_symlink())
        self.assertFalse((self.home / install.STAGING_NAME).exists())

    def test_failure_part_way_still_leaves_the_pause(self):
        left = []

        @contextlib.contextmanager
        def pause(pids, say):
            try:
                yield
            finally:
                left.append(True)

        real_rename = os.rename

        def failing_rename(src, dst):
            raise OSError("disk went away")

        install.os.rename = failing_rename
        self.addCleanup(setattr, install.os, "rename", real_rename)
        with self.assertRaises(OSError):
            self.run_install(pids=lambda: [4242], pause=pause)
        self.assertEqual(left, [True])

    def test_refuses_leftover_staging_directory(self):
        (self.home / install.STAGING_NAME).mkdir()
        with self.assertRaises(install.Refused):
            self.run_install()
        self.assertTrue(self.claude.is_symlink())
        self.assertTrue((self.repo / "projects").exists())

    def test_failure_part_way_moves_everything_back(self):
        real_rename = os.rename
        calls = []

        def failing_rename(src, dst):
            calls.append(src)
            if len(calls) == 3:
                raise OSError("disk went away")
            return real_rename(src, dst)

        install.os.rename = failing_rename
        self.addCleanup(setattr, install.os, "rename", real_rename)
        with self.assertRaises(OSError):
            self.run_install()
        install.os.rename = real_rename
        self.assertTrue(self.claude.is_symlink())
        for name in ("projects", "history.jsonl", ".credentials.json", "skills"):
            self.assertTrue((self.repo / name).exists(), name)
        self.assertFalse((self.home / install.STAGING_NAME).exists())
        self.assertTrue((self.repo / "skills" / "s").is_symlink())

    def test_symlink_to_another_directory_is_refused(self):
        self.claude.unlink()
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        self.claude.symlink_to(elsewhere)
        with self.assertRaises(install.Refused):
            self.run_install()
        self.assertEqual(self.claude.resolve(), elsewhere.resolve())


class CheckTest(InstallTestCase):
    def run_check(self):
        return install.check(
            self.home, self.repo, say=self.lines.append, pids=no_claude
        )

    def test_installed_is_quiet_and_zero(self):
        self.run_install()
        self.lines.clear()
        self.assertEqual(self.run_check(), 0)
        self.assertEqual(self.lines, [])

    def test_fresh_machine_is_nonzero(self):
        self.assertEqual(self.run_check(), 1)
        self.assertFalse(self.claude.exists())

    def test_legacy_layout_is_nonzero_and_unchanged(self):
        self.make_legacy()
        self.assertEqual(self.run_check(), 1)
        self.assertTrue(self.claude.is_symlink())
        self.assertTrue((self.repo / "projects").exists())

    def test_one_missing_link_is_named(self):
        self.run_install()
        (self.claude / "CLAUDE.md").unlink()
        self.lines.clear()
        self.assertEqual(self.run_check(), 1)
        self.assertEqual(len(self.lines), 1)
        self.assertIn("CLAUDE.md", self.lines[0])

    def test_conflict_is_nonzero(self):
        self.claude.mkdir()
        (self.claude / "settings.json").write_text("mine\n")
        self.assertEqual(self.run_check(), 1)


class RunningClaudeTest(unittest.TestCase):
    def test_finds_a_process_named_claude(self):
        TMP_ROOT.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix="test_install_") as tmp:
            # A process whose comm is "claude": a script of that name, which
            # blocks reading its stdin and says when it has started.
            fake = pathlib.Path(tmp) / "claude"
            fake.write_text("#!/bin/sh\necho started\nread line\n")
            fake.chmod(0o755)
            proc = subprocess.Popen(
                [str(fake)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
            )
            try:
                self.assertEqual(proc.stdout.readline(), b"started\n")
                self.assertIn(proc.pid, install.running_claude_pids())
            finally:
                proc.kill()
                proc.wait()
                proc.stdin.close()
                proc.stdout.close()
        self.assertNotIn(proc.pid, install.running_claude_pids())


class FrozenTest(unittest.TestCase):
    """install.frozen against a made-up /proc and /sys/fs/cgroup."""

    OWN = 1

    def setUp(self):
        TMP_ROOT.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix="test_install_")
        self.addCleanup(tmp.cleanup)
        self.proc = pathlib.Path(tmp.name) / "proc"
        self.root = pathlib.Path(tmp.name) / "cgroup"
        self.root.mkdir()
        self.lines = []
        self.add_process(self.OWN, "/user.slice/session-1.scope")

    def add_process(self, pid, group, frozen="1", v2=True):
        (self.proc / str(pid)).mkdir(parents=True)
        line = f"0::{group}\n" if v2 else f"5:freezer:{group}\n"
        (self.proc / str(pid) / "cgroup").write_text(line)
        directory = self.root / group.lstrip("/")
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "cgroup.freeze").write_text("0")
        # The kernel writes this file; here it says what the test wants seen.
        (directory / "cgroup.events").write_text(f"populated 1\nfrozen {frozen}\n")
        return directory

    def frozen(self, pids, timeout=1.0):
        return install.frozen(
            pids,
            say=self.lines.append,
            proc=self.proc,
            root=self.root,
            own_pid=self.OWN,
            timeout=timeout,
        )

    def test_freezes_each_cgroup_once_and_thaws(self):
        a = self.add_process(10, "/user.slice/app.slice/run-a.scope")
        self.add_process(11, "/user.slice/app.slice/run-a.scope")
        b = self.add_process(20, "/user.slice/app.slice/tmux-spawn-b.scope")
        with self.frozen([10, 11, 20]):
            self.assertEqual((a / "cgroup.freeze").read_text(), "1")
            self.assertEqual((b / "cgroup.freeze").read_text(), "1")
        self.assertEqual((a / "cgroup.freeze").read_text(), "0")
        self.assertEqual((b / "cgroup.freeze").read_text(), "0")
        self.assertTrue(any("froze 2 cgroup(s) holding 3" in l for l in self.lines))
        self.assertTrue(any("thawed 2" in l for l in self.lines))

    def test_no_processes_is_a_no_op(self):
        with self.frozen([]):
            pass
        self.assertEqual(self.lines, [])

    def test_thaws_when_the_block_raises(self):
        a = self.add_process(10, "/user.slice/run-a.scope")
        with self.assertRaises(KeyError):
            with self.frozen([10]):
                raise KeyError("boom")
        self.assertEqual((a / "cgroup.freeze").read_text(), "0")

    def test_process_that_exited_is_skipped(self):
        with self.frozen([999]):
            pass
        self.assertEqual(self.lines, [])

    def test_own_cgroup_is_refused_and_nothing_is_frozen(self):
        other = self.add_process(10, "/user.slice/run-a.scope")
        self.add_process(30, "/user.slice/session-1.scope")
        with self.assertRaises(install.Refused) as caught:
            with self.frozen([10, 30]):
                self.fail("the block must not run")
        self.assertIn("systemd-run --user --scope", str(caught.exception))
        self.assertEqual((other / "cgroup.freeze").read_text(), "0")

    def test_ancestor_of_own_cgroup_is_refused(self):
        self.add_process(30, "/user.slice")
        with self.assertRaises(install.Refused):
            with self.frozen([30]):
                self.fail("the block must not run")

    def test_sibling_with_the_same_prefix_is_not_own(self):
        a = self.add_process(30, "/user.slice/session-1")
        with self.frozen([30]):
            self.assertEqual((a / "cgroup.freeze").read_text(), "1")

    def test_unwritable_cgroup_is_refused(self):
        a = self.add_process(10, "/system.slice/x.service")
        (a / "cgroup.freeze").chmod(0o444)
        self.addCleanup((a / "cgroup.freeze").chmod, 0o644)
        if os.access(a / "cgroup.freeze", os.W_OK):
            self.skipTest("running as a user who may write anything")
        with self.assertRaises(install.Refused) as caught:
            with self.frozen([10]):
                self.fail("the block must not run")
        self.assertIn("may not freeze", str(caught.exception))

    def test_process_without_cgroup_v2_is_refused(self):
        self.add_process(10, "/x", v2=False)
        with self.assertRaises(install.Refused) as caught:
            with self.frozen([10]):
                self.fail("the block must not run")
        self.assertIn("cgroup v2", str(caught.exception))

    def test_not_frozen_in_time_is_refused_and_thawed(self):
        a = self.add_process(10, "/user.slice/run-a.scope", frozen="0")
        with self.assertRaises(install.Refused) as caught:
            with self.frozen([10], timeout=0.05):
                self.fail("the block must not run")
        self.assertIn("not", str(caught.exception))
        self.assertEqual((a / "cgroup.freeze").read_text(), "0")

    def test_cgroup_that_went_away_does_not_fail_the_thaw(self):
        a = self.add_process(10, "/user.slice/run-a.scope")
        with self.frozen([10]):
            shutil.rmtree(a)


class RealFreezerTest(unittest.TestCase):
    """install.frozen against the kernel, where systemd-run --user works."""

    def test_a_scope_is_frozen_and_thawed(self):
        if shutil.which("systemd-run") is None:
            self.skipTest("no systemd-run")
        proc = subprocess.Popen(
            ["systemd-run", "--user", "--scope", "--quiet", "--collect",
             "sleep", "60"],
            stderr=subprocess.PIPE,
        )
        self.addCleanup(proc.stderr.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        # systemd-run execs the command in the new scope; wait for the move.
        own = install.cgroup_of(os.getpid())
        deadline = time.monotonic() + 5
        group = install.cgroup_of(proc.pid)
        while group in (None, own) and time.monotonic() < deadline:
            if proc.poll() is not None:
                self.skipTest("systemd-run --user --scope does not work here: "
                              + proc.stderr.read().decode(errors="replace"))
            time.sleep(0.05)
            group = install.cgroup_of(proc.pid)
        if group in (None, own):
            self.skipTest("the process never got a scope of its own")
        directory = install.CGROUP_ROOT / group.lstrip("/")
        lines = []
        with install.frozen([proc.pid], say=lines.append):
            self.assertTrue(install.is_frozen(directory))
            state = (install.PROC / str(proc.pid) / "stat").read_text()
            # Frozen is not stopped: the state letter stays S (sleeping), so
            # no parent is told anything.
            self.assertEqual(state.rsplit(")", 1)[1].split()[0], "S")
        self.assertFalse(install.is_frozen(directory))
        self.assertTrue(any("froze 1 cgroup" in line for line in lines))


if __name__ == "__main__":
    unittest.main(verbosity=2)
