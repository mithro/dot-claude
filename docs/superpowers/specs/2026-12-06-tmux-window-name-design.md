# tmux window names for Claude sessions — design

Date: 2026-12-06. Size: small change (one new file in `bin/`, a call from the
status line, tests).

## Intent

Across five hosts about 27 tmux windows running Claude are still called `bash`,
so the status bar does not say what each one is. Name those windows
automatically, in the style of the hand-set names, without ever overriding a
name the user chose.

## Goals

- A Claude window gets a name of at most three shortish lowercase words joined
  by dashes (`g2n-ping-fix`, `tt-vga-cap`), derived from the session title.
  The only characters in a name are `a-z`, `0-9` and `-` (user's decision,
  after the first version also allowed dots and non-ASCII letters).
- A title set with `/rename` is the basis for the name, and the name follows
  later `/rename`s.
- A manually set window name is never changed.
- An auto-set name is visibly different from a manual one.
- Extremely light: no measurable cost on a status line refresh when nothing
  changed, and no excess model tokens.

## Non-goals

- Renaming tmux sessions, or windows not running Claude.
- Tidying existing manual names (including those with spaces).
- Cleaning up the leftover `default-N` grouped sessions on desktop.buddy.

## Anti-goals

- Overwriting a hand-set name, even once.
- A model call per status line refresh, or one that loads plugins and hooks.
- Slowing the status line down or making it fail.

## Constraints found

- `automatic-rename` and `allow-rename` are off on all five hosts, so tmux has
  no record of whether a name was hand-set. `bash` is the frozen creation-time
  name.
- tmux-resurrect restores window names but not per-window user options.
- Remote hosts use `tmux -L main`; `$TMUX` and `$TMUX_PANE` identify the server
  and pane, so no socket name is hard-coded.
- Claude Code cancels an in-flight status line script when a new refresh
  starts, so anything slow must be detached from it.
- No documented hook event fires on `/rename`. The status line input carries
  `session_name` (the `/rename` or `--name` title, else the generated title).
- `claude -p --bare` cannot be used: it never reads OAuth credentials.

## Approaches

- **A. Mechanical only.** Slugify the title and keep the first three words. No
  tokens, instant, but clumsy on long generated titles
  (`chrome-extension-fix`). Rejected, including as a fallback.
- **B. Model every time.** One detached Haiku call per new title. Good names,
  but pays for titles that already fit.
- **C. Mechanical when the title fits, model otherwise.** Chosen by the user,
  with one change from the original sketch: when the title is too long, the
  window is left alone until the model's name arrives (no interim mechanical
  name).

Carrier: the status line rather than a hook (user's choice), because it is the
only place that receives the title mid-session.

## Design

**Files.** `bin/tmux_window_name.py` holds all the logic, stdlib only.
`bin/statusline-email.py` calls it once per refresh with the parsed session
JSON, inside a guard so a naming failure can never break the status line
(traceback to stderr, status line still printed). Tests in
`bin/test_tmux_window_name.py`, run the same way as the status line tests.

**Fast path.** If `$TMUX_PANE` is unset or `session_name` is absent, do
nothing. Otherwise read a small per-pane state file in `$XDG_RUNTIME_DIR`
(keyed on the tmux server pid from `$TMUX` plus the pane id) holding the last
title handled. Same title: return. No tmux call, no model call.

**On a new title.**

1. Lowercase; runs of anything other than `a-z` and `0-9` become one dash.
2. If the title holds no other letter or digit, and the result is at most
   three words and at most 12 characters (see Width budget), it *fits*: that
   is the name. A title with another letter never fits (`café fix` would
   become `caf-fix`); it goes to the model. Apply the name, then record the
   title in the state file: a refresh cancelled part way through tries again.
3. Otherwise record the title first, then start a detached worker (new
   session, so a cancelled status line does not kill it) and return. Recording
   first is what bounds model calls: a title the state file cannot remember
   never starts a worker. There is no lock file; two refreshes that overlap
   within the same few milliseconds could each start one.

A title that is not valid Unicode (a lone surrogate, which JSON allows) is
ignored. The state file is read and written as bytes, so a title holding `\r`
compares equal on the next refresh.

**Worker.** Given the pane, it reads the title from the state file (a title
can hold a NUL or be longer than an argument may be), takes its first 200
characters and looks them up in a title-to-name cache; on a miss it runs

```
claude -p --safe-mode --model haiku --tools "" --strict-mcp-config
       --no-session-persistence --disable-slash-commands
       --system-prompt <rules, abbreviations and example names>
```

with the title on stdin (as an argument, one starting with `-` would be read
as an option) and a timeout. Measured on 2.1.337: about 850 input and 10
output tokens, 3-5 seconds. The reply must match `[a-z0-9]+(-[a-z0-9]+){0,2}` and be at most 12
characters; the reply's last line is taken as the answer. An unusable reply is
sent back once with its real character count (the model cannot count: over 119
live sessions on four hosts, 9 of 106 first answers were a character or two
over, and all 9 second answers were usable). After that, or on any failure or
timeout, the window is left
exactly as it is (user's decision: leave it at `bash` rather than apply a
clumsy or over-long name). The outcome, including a rejection, is cached per
title, so a title is only ever asked about once; the cache key also covers the
limits and the prompt, so changing either asks again. The cache is in the Claude
directory (`$CLAUDE_CONFIG_DIR` or `~/.claude`, under
`cache/tmux-window-name/`, which the repository ignores), not in
`$XDG_RUNTIME_DIR`: it outlives a reboot, so a restored window keeps the name
it had (user's decision).

**Applying a name.** Ask tmux for the pane's window name. Rename only if it is
*ownable*: one of the defaults (`bash`, `zsh`, `sh`, `claude`,
`claude-resume`) or it starts with the marker. Anything else is manual and is
left alone. The worker re-checks this just before renaming, and also checks
the pane's title has not changed again while it ran.

**Marker.** Auto names start with `✳`, the glyph Claude puts on its own
titles: `9:✳tmux-name-hook` beside a manual `2:tmux-org`. The marker is the
ownership record, so it survives tmux-resurrect, and typing any name without
it takes the window back permanently.

**Known abbreviations** (added 2026-12-07, user's request).
`bin/tmux_window_name.json` holds `{"abbreviations": {"wafer.?spaces?": "ws",
"fpgas.?onlines?": "fo", "tiny.?tapeouts?": "tt"}}`. It sits beside the script,
not in the Claude directory, so every host gets the same list by pulling. Each
long form is a regular expression (user's request), matched in any case and
only as a whole word, where a word ends at anything but a letter or digit
(`_` ends one, so `tiny_tapeout_demo` gives `tt_demo` and then `tt-demo`;
`tinytapeout8` is left alone). Only the first 2000 characters of a title are
searched, and a match that takes no characters is passed over. An unescaped `.` is any character, so `fpgas.?onlines?`
also covers `fpgas-online`. On a changed title, and only then, the title is
gone through once, left to right, and each match is replaced by its short form
before the fits test, so `wafer.space rebase` is `ws-rebase` with no model
call. Where two expressions match at the same place the one listed first wins,
and none sees another's output. A title that still does not fit goes to the
model already abbreviated, with a note naming the short forms to keep. The
model's cache goes by what it was asked, so changing the list asks again. A
short form must be made of what a name is made of; an entry that is not, an
expression that does not compile or that matches nothing at all, or a file
that cannot be read, is named on stderr and left out. The title in the state file stays
as Claude Code sent it.

**Known limits.**

- An auto name can outlive its title: if a window is `✳gsheets-fix` and the
  session is retitled to something the model gives no usable name for, the old
  marked name stays until the title changes again.
- State is keyed on the pane alone. Two Claude sessions whose status lines
  share one `$TMUX_PANE` would overwrite each other's title on every refresh.
- A tmux timeout or a failed model call is not retried until the title changes.
- The ownership check and the rename are two tmux calls.

**Un-renamed sessions** use Claude's generated title, which `session_name`
supplies when there is no custom one. *(My call.)*

## Width budget

Measured 2026-12-06: every attached client is 192 columns wide (one stray
80x24 client on ten64 ignored). `status-left` is capped at 10 columns.
`status-right` is hostname, time and a trailing space: 17 columns on x1c-work,
20 on big-storage, 22 on ten64 and desktop.buddy, 24 on the Amazon instance.
A window costs `I:` (2) + name + one flag column, with one separator between
windows, so windows 0-9 cost 39 + 10 x (average name width), plus about 3
columns for windows showing two flags (`#-`).

    192 - 10 - 24 - 39 - 3 = 116  ->  11.6 columns per name (Amazon, tightest)
    192 - 10 - 17 - 39 - 3 = 123  ->  12.3 columns per name (x1c-work)

So names must average 11 columns or fewer, marker included. Limits chosen
*(my call)*: the model is asked for 10 characters or fewer, and any auto name
over 12 characters (13 columns with the marker) is refused. Ten auto names all
at the hard limit would overflow by 4-11 columns; in practice short manual
names (`h`, `net`) and the 10-character target keep the average under budget.
Both numbers are constants at the top of the file.

## Refresh timing

The name updates when the status line next refreshes after the title changes
(user accepted this). No `refreshInterval` timer is added.

## Left to the builder

State file format, timeout value, and the wording of the one-line system
prompt (start from: "Rewrite the session title as a tmux window name: at most
three short lowercase words joined by dashes, 10 characters or fewer if
possible and never more than 12, keep the most distinctive words, abbreviate
hard. Reply with the name only."). Confirm `✳` occupies one column in tmux.
