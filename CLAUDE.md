## About this repo

This is a personal Claude Code plugin marketplace (`mithro-personal`).

### Setup

```
claude plugin marketplace add mithro/dot-claude
```

### Structure

- `.claude-plugin/marketplace.json` — Marketplace catalog
- `marketplace/` — Plugin source directories
- `settings.json` — Permission allow rules and machine-specific config
- `GitHub.md` — Reference: GitHub repository setup commands (also available as `github-setup` skill)
- `bin/statusline-email.py` — Status line (account in its claude-profile colour, then the cwd); `~/.claude` is itself a checkout of this repo and `settings.json` runs `~/.claude/bin/statusline-email.py` in place, so it updates by pulling, not copying; tests: `uv run --no-project bin/test_statusline_email.py`

### Plugins

- `agent-*` — 21 specialized agents (code-reviewer, debugger, django-developer, etc.)
- `hook-*` — 9 hooks (allow-ssh, block /tmp, stderr, SSH hash, SSH unsafe options, force-push, inline scripts, gitconfig safe.directory, megacommits)
- `my-conventions` — Universal coding conventions (Python/uv, dates, commits, etc.)
- `github-repo-setup` — GitHub repository configuration tools and skills
- `google-sheets` — Google Sheets layout conventions skill + `sheetcheck.py` (column fit from data, lint)
- `nested-chrome` — `launching-nested-chrome` skill + `claude-chrome guard` hooks (the `claude-chrome` binary from the `claude-profile` package, mithro/go-claude-profile): agent Chromes on a nested display, browser tools kept in the granted one, Playwright off the desktop. Read `marketplace/nested-chrome/DESIGN.md` before changing it
- `chrome-extensions` — `developing-chrome-extensions` skill (SKILL.md plus one file per task: loading, automated tests, manual testing, debugging, packaging) + `scripts/chromeext_harness.py` (Xvfb + private D-Bus + `filechooser-portal` + throwaway profile + real Chrome); tests need google-chrome, Xvfb and `filechooser-portal` on PATH: `cd marketplace/chrome-extensions/skills/developing-chrome-extensions && uv run --no-project --with pytest --with playwright --with websockets pytest example/`. Re-run `chromeext_harness.py flags example/extension` when Chrome's major version changes and update the table in SKILL.md
- `background-tasks` — `monitoring-background-tasks` skill + scripts (`bgcheck.py` unfiltered process tree, `uitasks.py` Background-dialog capture via tmux, `pane_send.py` / `pane_compact.py` for other sessions' panes); tests: `uv run --no-project marketplace/background-tasks/skills/monitoring-background-tasks/scripts/test_bgtasks.py`

### Hooks: conventions

- Every hook has a `hooks/test_*.py`; run them all with `uv run --no-project run_hook_tests.py`. Every bypass or false positive found in review becomes a test case before the fix.
- A deny must put its explanation in `hookSpecificOutput.permissionDecisionReason` — that is the only field Claude Code shows to the model. `systemMessage` is rendered to the user only; the model never sees it.
- Fail open *visibly*: on a hook bug, print a traceback to stderr and exit 1 (non-blocking error, shown to the user). Never exit 0 with `{}` on an exception — that hides the bug.
- Bash-command hooks must not treat quoted text as shell syntax: blank out quoted spans (keeping `$( )` inside double quotes, which does run) or tokenise with `shlex` and judge one simple command at a time. Whole-line regexes deny commit messages and grep patterns.
- Edit checks compare `old_string` against `new_string` (counts of offending lines) so an unchanged context line is not re-denied; the Edit tool's field is `new_string`, not `new_text`.
- `hook-allow-ssh` is a **whitelist**, not a blacklist: anything it does not positively recognise falls through to normal prompting. Never add a flag, `-o` option, rsync option or pipe filter to its safe sets without checking it cannot run or write anything locally.
