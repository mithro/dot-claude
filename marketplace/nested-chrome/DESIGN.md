# nested-chrome: how it works

## Goal

Chrome browsers for Claude that are like the user's normal one (same profile,
logins and extensions) but never disturb it: no windows opening or closing, no
"is debugging this browser" bar, no focus taken where the user is looking or
typing. A Claude session must never use the wrong browser.

## Two layers

- **Nested display** (Xephyr): started once if missing, then left open whatever
  the Chromes in it do.
- **Chromes** in it: started and stopped as needed. One with the right setup is
  reused; a running one with the wrong setup is left alone, as other sessions
  may use it, and another profile is used.

## Two kinds of profile

| | General purpose | Single purpose |
|---|---|---|
| Command | `start` | `start --purpose NAME` |
| Directory | `~/.config/chrome-nested-<account>[-cdp][-N]` | `~/.config/chrome-purpose-NAME` |
| Content | a copy of the account's Chrome profile, sync identity removed | fresh, never a copy: the Claude extension and the logins for NAME |
| How many | as many as setups need | exactly one, as its logins exist nowhere else |
| Created | when missing | only with `--fresh`, so that a typo creates nothing |
| Wrong setup while running | another profile is used | `start` fails and the user decides |
| `--refresh`, `--profile`, `--cdp` | yes | refused |

Neither `start` ever returns a profile of the other kind. Both kinds run in the
same nested display, under the same record and hook.

A single-purpose profile can have a page that opens whenever it starts
(`--home URL`) and a theme colour that makes its window recognisable
(`--color RRGGBB`); both are remembered. It saves passwords, and keeps session
cookies: Chrome drops those unless set to continue where it left off. No tabs
come back, as the saved tabs are deleted before every start. Autofill of
addresses and cards, translation and search suggestions are off.

`--hosts A,B` limits it to those hosts, their subdomains and what the Claude
extension needs; all else goes to a proxy that does not exist and fails with
`ERR_PROXY_CONNECTION_FAILED`. `status` shows the list. These settings change
only while the Chrome is stopped, and a Chrome running without them is refused.

`adopt DIR --purpose NAME [--device ID]` turns an existing dedicated
user-data-dir into a single-purpose profile by moving it (its Chrome must be
closed), so its logins and deviceId stay as they are.

## Closing a Chrome

`stop`, `stop-display` and the one restart that identifies a new profile first
close the windows as their X button does (`WM_DELETE_WINDOW`). SIGTERM alone
skips the pages' unload handlers, and a site that saves its login there
(Discord) comes back logged out. A hung Chrome cannot be closed this way.

At logout and shutdown a systemd user unit does the same: one per Chrome,
`nested-chrome-close-<pid>`, which does nothing until it is stopped. It is
ordered after the unit that Chrome is in (Chrome moves itself into a scope of
its own), the display's and `graphical-session.target`, so it is stopped before
them. It names its Chrome by pid, so it never closes the next one. Xephyr, the
clipboard bridge and Chrome run in scopes, so they outlive the terminal.

## Three parts

### 1. `start` does all the work and all the checks

Claude runs `nested_chrome.py start` explicitly, following the skill. No hook
ever runs it. `start`:

1. deletes this session's record;
2. starts the nested display if there is none;
3. finds, starts, repairs or creates the right Chrome (levels below);
4. works with the user on logins if needed (exit 2, `NEEDS USER`);
5. proves the extension is connected, working and really in that Chrome: a
   blank tab it opens must appear in that Chrome's session files;
6. leaves Claude Code's saved default browser on that deviceId;
7. only then records "this session uses deviceId X" and prints X.

If any step fails there is no record.

| Level: `start` finds | It does |
|---|---|
| a working Chrome | returns its deviceId |
| a stopped or crashed profile | starts it, checks the extension |
| a suspended process | resumes it |
| no window | reopens one |
| a hung Chrome (no answer on its own socket for 30 s) | restarts it on the same profile; the only case in which an identified, running Chrome is restarted |
| a login or permission missing | shows the user the right page in front, exit 2 |
| no profile | creates it, then as above; learns its deviceId by restarting it once and seeing which ID goes and returns, so nothing is opened in an unidentified browser |
| a running Chrome with the wrong setup | leaves it alone, uses another profile |

### 2. The record

`$XDG_RUNTIME_DIR/nested-chrome-sessions/<session id>.json`: the Chrome's
profile directory, its deviceId, and whether this session has selected it. It
means "this was right when `start` checked it".

| Who | Does what to it |
|---|---|
| `start` | deletes it first, writes it last |
| `stop`, `stop-display` | delete the records of every Chrome they close |
| `start --refresh`, `setup --forget` | delete the records for that profile, whose ID changes |
| a session that starts, resumes or forks | deletes its own, so it begins with `start` |
| the hook | reads it, and notes when `select_browser` succeeded |

### 3. The hook only compares

`hooks/guard_browser.py` reads that one file. It starts, probes and repairs
nothing, and does not look at whether Chrome is alive.

| Claude calls | Allowed if |
|---|---|
| `list_connected_browsers` | this session has a record |
| `select_browser` | the ID is the recorded one |
| any other browser tool | this session has a record and has selected that ID |
| `switch_browser`, or choosing a browser inside `browser_batch` | never: the hook cannot know which browser results |

A refusal tells Claude to use the skill, or, if a record exists, to select the
recorded ID. Being refused is the normal way a session finds out that it needs
the skill. The hook fails closed: a bug in it must not let a call through.

## How a session goes

```
navigate(...)          hook: refused, nothing set up, use the skill
start                  checks, repairs, logins -> records X, prints deviceId=X
select_browser(X)      hook: X is the recorded ID, allowed
navigate(...)          hook: allowed
  ... normal browser tools, no skill involved ...
a call times out
start                  same or repaired Chrome -> records X, prints it
select_browser(X)      and on
```

So Claude calls the skill only when no session exists, when it has to work out
which browser to use, or when one stops responding.

## Why the hook does not check more

It once asked Claude Code for the connected browsers before every call. That
started a `claude` process each time: 1.2 s, of which the query took 41 ms.
Those checks belong in `start`.

## Known gaps

- When a session's browser disconnects, Claude Code silently moves the session
  to the saved default if connected, else to the only connected browser. `start`
  leaves the default on X, but if X is disconnected, or another session changed
  the default, a call can reach another browser. The hook does not see this.
- Leaving the default on X also means that sessions which selected nothing, and
  do not have this plugin, use the nested Chrome.
- A choice of browser in the Claude app (remote-controlled session) may override
  the session's selection.
- That subagents carry their parent's session ID, and so its record, is expected
  but not documented by Claude Code.
- `google-chrome` or `xdotool` run directly from Bash are covered by the skill's
  text only. `nested_chrome.py x <name> CMD` is the safe way.

- A crash or power loss ends Chrome without closing its windows, so a login saved
  on unload is lost then.
- The logout guard is tested by stopping its units together, not by a real logout.
- A page that asks "Leave site?" delays the close until it is killed after 10 s.
- The host limit does not cover WebRTC (UDP) and cannot tell pages of an allowed
  host apart. claude.ai and the extension's other hosts are always allowed.

## Playwright

A separate question: would it open on the user's desktop? `guard_playwright.py`
inspects the running server. Headless, or on an Xephyr, Xvfb or Xvnc display, it
runs freely; on the desktop, under Wayland or if unknown, the user is asked.

## Not designed yet

Remote sessions: Claude on another machine than the Chrome.
