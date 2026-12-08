# `/etc/claude-code`

Files installed into `/etc/claude-code/` by `rcfiles/setup.sh` (the `claude`
function). Claude Code on Linux reads `/etc/claude-code/managed-settings.json`
as *managed* (policy) settings: every `claude` process loads it, whatever
`--setting-sources` or the Agent SDK's `settingSources` option says, and it
overrides the user's `~/.claude/settings.json`.

## `managed-settings.json`

Holds two settings that must be the same for every `claude` process, in
every profile (`~/.claude-NAME`, whose `settings.json` is its own copy) and
for processes that never read the user settings at all.

### `cleanupPeriodDays`

Also in `../settings.json`; the copy here is the one that always applies.

Claude Code deletes transcripts in `~/.claude/projects/` older than
`cleanupPeriodDays` (default 30) when it starts. A tool that runs `claude`
through the Agent SDK with `settingSources: []` never loads `settings.json`,
so its CLI sweeps at the default 30 days.

That happened in 2026. episodic-memory 1.0.15 bundled Agent SDK 0.1.77,
which came with its own Claude Code 2.0.77. Its summariser ran that copy
without user settings on every session start. Between July and October it
deleted every transcript older than 30 days on one laptop, although
`settings.json` said 1095. A test with a 40-day-old and a 10-day-old decoy
transcript reproduced it: the bundled CLI, run with `--setting-sources ""`,
deleted the 40-day one and kept the 10-day one.

episodic-memory 1.6.0 still passes `settingSources: []`. The managed file
keeps the retention period the same for every `claude` process.

### `env.DISABLE_AUTOUPDATER`

Switches off Claude Code's own background updater. Every running session
checks for a new version and installs it, so with dozens of sessions open a
release is fetched and swapped in at a time nobody chose, by whichever
session noticed first.

Updates are instead made by one job per machine: the
`claude-update.timer` user unit in `rcfiles/systemd/user/` runs
`claude update` once an hour. `DISABLE_AUTOUPDATER` stops only the
background check; a manual `claude update` still works with it set (the
switch that blocks that as well is `DISABLE_UPDATES`, which is not used).

## Installing

`setup.sh` installs this file if `/etc/claude-code/managed-settings.json` is
missing, and replaces an installed file that is identical to an earlier
version of this one in git. An installed file that matches no version was
changed by hand: `setup.sh` prints a diff and leaves it alone.
