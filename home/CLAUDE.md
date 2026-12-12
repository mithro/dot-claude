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
the pull request. A report from a sub-agent without it is not a review: never
call it one, never count it towards "reviewed", and never merge on it.

Full access means the reviewer could, and did:

- get the exact diff under review with `git diff <base> <head>` (a fetched or
  summarised diff is not the diff);
- read any file of the repository at that head commit;
- read the pull request, with `gh pr view` and `gh pr diff`;
- run the code and its tests.

So, for every pull request, before it is merged:

1. Start an independent reviewer of its own for it: a sub-agent that did not
   write the code, of a type that has the Bash tool. Check the type's tool list
   first. `feature-dev:code-reviewer` has no Bash: do not use it for this.
2. Give it the checkout, the base and head commits and the pull request number.
   Have it start by confirming that it has that diff, and end with what it ran
   and what it could not see or run.
3. Read that last part before the verdict. If it lacked any of the access
   above, throw the review away, fix the access and review again. "Merge" from
   a reviewer that could not see the code means nothing.
4. A commit pushed after the review has not been reviewed, however small: have
   it reviewed before merging.

When asked whether something was reviewed, say what the reviewer could not see
or run in the first sentence, not in a footnote.
