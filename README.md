# dot-claude

Personal [Claude Code](https://claude.com/claude-code) plugin marketplace and
user configuration.

## Setup

```bash
git clone git@github.com:mithro/dot-claude.git ~/github/mithro/dot-claude
uv run --no-project ~/github/mithro/dot-claude/install.py          # preview
uv run --no-project ~/github/mithro/dot-claude/install.py --apply
claude plugin marketplace add mithro/dot-claude
```

`install.py` links `settings.json`, the global `CLAUDE.md` and the status-line
script into `~/.claude`. `~/.claude` itself is a normal directory that Claude
Code fills with its own state; nothing of that lands in this checkout. A file
already in `~/.claude` that differs from the repository's copy is reported and
left alone.

On a machine set up before December 2026, `~/.claude` is a symlink to this
checkout. There `install.py --apply` first moves Claude Code's state out of
the checkout into a new `~/.claude` directory. Claude Code sessions can stay
running: each one's cgroup is frozen for the move (milliseconds) and thawed
after it. Run it from a shell that is not inside a Claude Code session, or as
`systemd-run --user --scope --quiet -- ./install.py --apply`; it refuses, with
nothing changed, when it would have to freeze the cgroup it runs in.

Then enable plugins per-machine:

```bash
claude plugin enable agent-debugger@mithro-personal
claude plugin enable hook-block-tmp-creation@mithro-personal
claude plugin enable my-conventions@mithro-personal
# etc.
```

### Keeping Claude Code off `/tmp`

The hook and conventions only steer the model. Claude Code itself puts its
per-session temp tree — including the scratchpad the system prompt tells the
model to use — under `$TMPDIR/claude-<uid>/`, and the Bash tool does not set
`$TMPDIR` for the commands it runs. On machines where `/tmp` is a RAM-backed
tmpfs, move both on disk in `~/.claude/settings.json`:

```json
"env": {
  "CLAUDE_CODE_TMPDIR": "/home/tim/.claude-tmp",
  "TMPDIR": "/home/tim/.claude-tmp"
}
```

Keep `<dir>/claude-<uid>` within 44 bytes: longer paths overflow the AF_UNIX
socket limit and child processes silently fall back to `/tmp`. Nothing clears
this directory on reboot, so add your own retention (e.g. systemd-tmpfiles).

## Plugins

### Agents (21)

Specialized agents for various development tasks:

| Plugin | Description |
|--------|-------------|
| `agent-accessibility-tester` | WCAG 2.1 compliance, semantic HTML, ARIA, keyboard nav |
| `agent-api-designer` | REST API design, DRF, OpenAPI, versioning |
| `agent-backend-architect` | Scalable API design, microservices, distributed systems |
| `agent-celery-expert` | Async task debugging, retry strategies, queue management |
| `agent-code-reviewer` | Code quality, security vulnerabilities, best practices |
| `agent-cpp-pro` | Modern C++20/23, systems programming, high-performance computing |
| `agent-csharp-developer` | Modern .NET, ASP.NET Core, Blazor, cross-platform |
| `agent-data-scientist` | SQL optimization, Django ORM, data visualization, Pandas |
| `agent-debugger` | Root cause analysis, systematic debugging, profiling |
| `agent-deployment-engineer` | Production deployment, zero-downtime, WSGI/ASGI |
| `agent-devops-engineer` | CI/CD, Docker, GitHub Actions, infrastructure as code |
| `agent-django-developer` | Django 5.2+, REST APIs, async views, Celery |
| `agent-documentation-writer` | API docs, docstrings, architecture docs |
| `agent-error-detective` | Error patterns, stack traces, Sentry integration |
| `agent-performance-engineer` | Profiling, caching, async performance, optimization |
| `agent-postgres-pro` | PostgreSQL 17, JSONB, full-text search, query tuning |
| `agent-python-pro` | Modern Python 3.11+, type safety, async programming |
| `agent-security-auditor` | OWASP Top 10, dependency scanning, security review |
| `agent-solution-researcher` | Multi-approach evaluation, trade-off analysis |
| `agent-sre-engineer` | Monitoring, observability, incident response, SLOs |
| `agent-test-specialist` | Django/pytest, browser testing, test coverage |

### Hooks (9)

Enforcement hooks for SSH, git, and command safety:

| Plugin | Description |
|--------|-------------|
| `hook-allow-ssh` | Auto-allows SSH/scp/rsync to configured hosts (eliminates permission prompts). A whitelist: known-harmless flags/`-o` options, uploads to remote tmp dirs only, pipes only into read-only filters; never anything that also runs or writes locally |
| `hook-block-tmp-creation` | Blocks file creation in `/tmp/`, incl. indirect use (`VAR=/tmp/…`, `--out /tmp/…`, `-v /tmp/…:`, `cd /tmp`) (use project-local `tmp/`) |
| `hook-block-stderr-to-null` | Blocks silencing stderr: `2>/dev/null`, `>/dev/null 2>&1`, `&>/dev/null`, `2>&-` (keep diagnostic output visible) |
| `hook-block-ssh-hash-hostnames` | Blocks SSH `-H` flag and `HashKnownHosts` (keep known_hosts readable) |
| `hook-block-ssh-unsafe-options` | Blocks `StrictHostKeyChecking=no` and `UserKnownHostsFile=/dev/null` on the command line or in ssh config files |
| `hook-block-inline-scripts` | Blocks `python [flags] -c` and expanding heredocs (write to a file first) |
| `hook-safe-force-push` | Blocks every direct force push: `--force`, `-f`, `--force-with-lease`, `+refspec` (use `git safe-force-push <branch>`) |
| `hook-block-gitconfig-safe-directory` | Blocks adding `[safe]`/`safe.directory` to any gitconfig (fix ownership instead) |
| `hook-block-megacommits` | Blocks oversized commits (>15 files or >400 added lines); override with `ALLOW_MEGACOMMIT=1` |

All deny hooks report their reason in `hookSpecificOutput.permissionDecisionReason`
(the field the model sees) and fail open *visibly* (exit 1 + traceback on stderr)
if they hit a bug. Bash-command hooks ignore text inside quotes (a commit message
or grep pattern mentioning `2>/dev/null` is not a redirection), and Edit checks
compare `old_string` with `new_string` so unchanged context lines are not
re-denied. Each hook has tests under its `hooks/` directory; run them all:

```bash
uv run --no-project run_hook_tests.py            # everything
uv run --no-project run_hook_tests.py allow-ssh  # one plugin
```

### Productivity (5)

| Plugin | Description |
|--------|-------------|
| `my-conventions` | Personal coding conventions: Python/uv, ISO dates, small commits, Apache 2.0, etc. |
| `github-repo-setup` | GitHub repository configuration skill and tag ruleset script |
| `google-sheets` | Google Sheets layout skill (`laying-out-google-sheets`) and `sheetcheck.py` column-fit / lint tool |
| `nested-chrome` | Agent Chromes on a nested display (`launching-nested-chrome`) through the `claude-chrome` binary from the `claude-profile` package, and a hook that keeps browser tools in the granted Chrome |
| `background-tasks` | Background-work monitoring skill (`monitoring-background-tasks`) with process-tree, TUI-dialog capture and tmux pane send/compact scripts |

## Structure

```
dot-claude/
├── .claude-plugin/
│   └── marketplace.json          # Marketplace catalog (37 plugins)
├── marketplace/
│   ├── agent-*/                  # 21 agent plugins
│   ├── hook-*/                   # 9 hook plugins (each with hooks/test_*.py)
│   ├── my-conventions/           # Coding conventions (SessionStart hook)
│   └── github-repo-setup/       # GitHub config skill + scripts
├── etc-claude-code/              # Installed to /etc/claude-code/ by rcfiles setup.sh
│   └── managed-settings.json     # cleanupPeriodDays for every claude process
├── home/
│   └── CLAUDE.md                 # Linked as ~/.claude/CLAUDE.md (global instructions)
├── bin/
│   └── statusline-email.py       # Linked into ~/.claude/bin/ (status line)
├── install.py                    # Links the above into ~/.claude; migrates the old layout
├── run_hook_tests.py             # Runs every hook plugin's tests
├── settings.json                 # Linked as ~/.claude/settings.json (user settings)
├── CLAUDE.md                     # Instructions for working in this repo
├── GitHub.md                     # Reference: GitHub setup commands
└── LICENSE                       # Apache 2.0
```

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) for the full license text.

## Author

Tim 'mithro' Ansell
