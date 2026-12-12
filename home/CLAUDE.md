# Global instructions

This file is `~/.claude/CLAUDE.md` (a link into `mithro/dot-claude`, made by
its `install.py`), so it is loaded into every Claude Code session in every
project.

The personal coding conventions are not here. They come from the
`my-conventions` plugin of the `mithro-personal` marketplace, which adds them
at the start of each session. If that section is missing from a session, the
plugin is not installed or not enabled: say so, do not carry on without them.

## Code review by sub-agents

A code review counts only if the reviewer had full access to the code and to
the pull request, and used it. A report from a sub-agent without it is not a
review, whatever its verdict: never call it one, never count it towards
"reviewed", and never merge on it.

Full access means the reviewer had, and used:

- the repository checked out at the head commit, able to read any file in it;
- the exact diff, which it got itself with git from the merge base to the head
  commit, not one pasted, summarised or fetched from a web page for it;
- the pull request, with `gh pr view` and `gh pr diff`;
- a shell, in which it ran the tests and whatever the change affects.

Only this may be missing: what does not exist (no pull request, no tests,
nothing to run), what cannot be run on this machine at all, and what must not be
run for a review because it would change a live system, spend money or use real
accounts. The reviewer then names it and why, and you pass that on to the user.
A reviewer without the checkout, the diff or a shell is never excused.

When a sub-agent reviews a change, or a pull request is to be merged because
one did:

1. Use an independent sub-agent: one that did not write the code and is not a
   fork of the session that did, of a type that has the Bash tool and is meant
   for more than searching, such as `general-purpose`. Check the type's tool
   list first. `feature-dev:code-reviewer` has no Bash: never use it for this.
2. Give it the checkout, the base and head commits and the pull request number.
   Have it start by confirming that it has that diff, and end with what it ran
   and what it could not see or run.
3. Read that last part before the verdict. If it is missing, or shows access
   the reviewer did not have or did not use, the review does not count: fix the
   cause and have the change reviewed again. Still check any bug it reported.
4. A commit pushed after the review has not been reviewed, however small: do
   not merge on the earlier review until it has been. The same reviewer may
   check it, from the old head commit to the new one, with the same access.

Checks made along the way, such as a task's reviewer given only a diff file,
are fine, but they are not this review.

Whenever you say that something was reviewed, asked or not, say with it what
the reviewer could not see or run. If no review counts, or the user waived it,
say "not reviewed".
