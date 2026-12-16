## About this repo

This is a personal Claude Code plugin marketplace (`mithro-personal`).

### Setup

```
uv run --no-project install.py --apply
claude plugin marketplace add mithro/dot-claude
```

### Structure

- `.claude-plugin/marketplace.json` — Marketplace catalog
- `marketplace/` — Plugin source directories
- `settings.json` — User settings, linked as `~/.claude/settings.json`. Claude Code rewrites it through the link (`/model`, `/config`, plugin toggles), so expect it to show as modified
- `GitHub.md` — Reference: GitHub repository setup commands (also available as `github-setup` skill)
- `install.py` — Links the files Claude Code reads into `~/.claude` (`settings.json`, `home/CLAUDE.md` as `CLAUDE.md`, `bin/statusline-email.py`). `~/.claude` is a real directory holding Claude Code's own state; only those three are links into this checkout. Also migrates a machine where `~/.claude` is still a symlink to the checkout. To link another file, add it to `LINKS`; tests: `uv run --no-project test_install.py`
- `home/CLAUDE.md` — The global instructions, loaded in every project. This file (the repo's own `CLAUDE.md`) loads only when working in this repo
- `bin/statusline-email.py` — Status line (account in its claude-profile colour, then the cwd; at the right of the row, from the session JSON: the model, short and in its family's colour (`o55` for Opus 5.5, `f52` for Fable 5.2; a non-Claude model by its whole name), how full the context is and the tokens in it, when the prompt cache expires, and the quota used and the time to reset of each window in `rate_limits`, e.g. `o55  ctx↻ 46% (183k/400k)  cache↻ 12:04PM  12% (4d 9h)`; a `↻` says Claude Code compacts by itself, at that limit (`autoCompactEnabled`) or when a long conversation is left idle (`idleCompaction`), both read from Claude Code's settings files as it does not send them; the cache time is written as the clock in the tmux status line is, `CLOCK_ZONE` and `CLOCK_FORMAT` being copies of `~/.tmux.conf`'s); `settings.json` runs it as `~/.claude/bin/statusline-email.py`, a link into this checkout, so it updates by pulling, not copying; tests: `uv run --no-project bin/test_statusline_email.py`
- `bin/tmux_window_name.py` — Names the tmux window after the Claude session's title (`/rename`, else the generated one); imported by the status line on every refresh (it is not linked into `~/.claude/bin`: Python resolves the link and finds it beside the real script), so an unchanged title must stay one file read with no subprocess. Auto names start with `✳` and only a window named `bash`/`zsh`/`sh`/`claude`/`claude-resume` or already starting with `✳` is ever renamed — any other name is the user's. A name is `a-z`, `0-9` and `-` only. A title over 3 words or 12 characters, or holding any other letter, goes to one detached worker making one `claude -p --safe-mode` Haiku call (a second if the first answer is unusable); no usable reply leaves the window alone; replies are cached in `~/.claude/cache/tmux-window-name/`. Known abbreviations are in `bin/tmux_window_name.json`, beside the script, as case-insensitive, whole-word regular expressions (`tiny.?tapeouts?` → `tt`), put into the title before anything else and read only when a title changes. Design: `docs/superpowers/specs/2026-12-06-tmux-window-name-design.md`; tests: `uv run --no-project bin/test_tmux_window_name.py`

### Plugins

- `agent-*` — 21 specialized agents (code-reviewer, debugger, django-developer, etc.)
- `hook-*` — 9 hooks (allow-ssh, block /tmp, stderr, SSH hash, SSH unsafe options, force-push, inline scripts, gitconfig safe.directory, megacommits)
- `my-conventions` — Universal coding conventions (Python/uv, dates, commits, etc.)
- `github-repo-setup` — GitHub repository configuration tools and skills
- `google-sheets` — Google Sheets layout conventions skill + `sheetcheck.py` (column fit from data, lint)
- `nested-chrome` — `launching-nested-chrome` skill + `claude-chrome guard` hooks (the `claude-chrome` binary from the `claude-profile` package, mithro/go-claude-profile): agent Chromes on a nested display, browser tools kept in the granted one, Playwright off the desktop. Read `marketplace/nested-chrome/DESIGN.md` before changing it
- `background-tasks` — `monitoring-background-tasks` skill + scripts (`bgcheck.py` unfiltered process tree, `uitasks.py` Background-dialog capture via tmux, `pane_send.py` / `pane_compact.py` for other sessions' panes); tests: `uv run --no-project marketplace/background-tasks/skills/monitoring-background-tasks/scripts/test_bgtasks.py`

### Hooks: conventions

- Every hook has a `hooks/test_*.py`; run them all with `uv run --no-project run_hook_tests.py`. Every bypass or false positive found in review becomes a test case before the fix.
- A deny must put its explanation in `hookSpecificOutput.permissionDecisionReason` — that is the only field Claude Code shows to the model. `systemMessage` is rendered to the user only; the model never sees it.
- Fail open *visibly*: on a hook bug, print a traceback to stderr and exit 1 (non-blocking error, shown to the user). Never exit 0 with `{}` on an exception — that hides the bug.
- Bash-command hooks must not treat quoted text as shell syntax: blank out quoted spans (keeping `$( )` inside double quotes, which does run) or tokenise with `shlex` and judge one simple command at a time. Whole-line regexes deny commit messages and grep patterns.
- Edit checks compare `old_string` against `new_string` (counts of offending lines) so an unchanged context line is not re-denied; the Edit tool's field is `new_string`, not `new_text`.
- `hook-allow-ssh` is a **whitelist**, not a blacklist: anything it does not positively recognise falls through to normal prompting. Never add a flag, `-o` option, rsync option or pipe filter to its safe sets without checking it cannot run or write anything locally.
