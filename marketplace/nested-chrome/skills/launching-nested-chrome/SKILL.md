---
name: launching-nested-chrome
description: Use when a website must be driven with the Claude in Chrome tools and no deviceId for this session is known yet, no browser is connected, several are connected and it is unclear which to select, a browser call was refused by a hook, the selected browser stopped responding (timeouts, disconnected, not in list_connected_browsers), or claude-chrome printed NEEDS USER. Linux only.
---

# Getting an agent Chrome

Agents use their own Chromes, run by `claude-chrome` (from the
`claude-profile` package), on a nested display where nothing they do
reaches the user's desktop. This skill answers: **which deviceId should this
session use?**

```bash
claude-chrome start [NAME]
```

It ends with `deviceId=<id>`, validated. Pass that to
`mcp__claude-in-chrome__select_browser`, then use the normal
mcp__claude-in-chrome__ tools. Without NAME it starts the first of
`CLAUDE_CHROMES` (set by `claude-profile run`), else the account Chrome of
this session's Claude account. `start` opens no page: use `navigate`.

| Situation | Next call |
|---|---|
| no deviceId known in this session | `start`, then `select_browser` |
| deviceId known and selected | the mcp__claude-in-chrome__ tool itself; do not run `start` again |
| calls time out, or the browser is disconnected | `start`, then `select_browser` with the ID it prints |
| a hook refused a call | what it says |
| work finished | `tabs_close_mcp` for your own tabs only; leave the Chrome running |

A missing account Chrome is made as a copy of the user's own Chrome profile
signed in to that account (the user's Chrome must be closed meanwhile). The
copy carries its website logins, saved passwords and history: say so to the
user before the first `start` of a new Chrome. `--fresh` makes it empty
instead; `--profile DIR` picks which of its profiles to copy (a directory name such as `Default` or `Profile 2`).

Not installed (`command not found`, or the hook says so)? Stop and ask the
user to install `claude-profile` as in
https://github.com/mithro/go-claude-profile#install. Never use another
browser meanwhile.

| Exit | Meaning | You |
|---|---|---|
| 0 | ready, granted to this session | `select_browser` with the printed ID |
| 1 | refused | the message names the fix; do it if it is yours, else tell the user |
| 2 | `NEEDS USER` | the setup steps below |
| 64 | usage error | fix the command |

## Commands

| Command | Use |
|---|---|
| `start [NAME] [--fresh\|--profile DIR]` | get a working, granted Chrome (also repairs a hung or suspended one) |
| `start PURPOSE` | this account's own Chrome for that purpose, added when it has none; `--purpose` only for a new purpose the user asked for (see "Purpose Chromes belong to one account") |
| `list [--json]` | every Chrome user-data-dir on the host, with its sign-in and running browser (read only) |
| `status [NAME]` / `check [NAME]` | what runs, deviceId, `theme:` (see "Theme"), grants / revalidate and re-grant |
| `screenshot NAME -o shot.png [--window]` | see the nested display, then Read the PNG |
| `click NAME X Y [--window]`, `type NAME TEXT`, `key NAME ctrl+l Return` | drive Chrome's own UI (dialogs, `chrome://` pages); only NAME's windows |
| `windows NAME [--all]` | NAME's windows, topmost first, with geometry |
| `release NAME` | driving refused because a key or button is held, or Caps Lock is on |
| `setup NAME [--forget]` | show the setup pages again; `--forget` after the extension was reinstalled |
| `x NAME -- CMD...` | run another X program on the nested display with NAME in front |
| `cdp NAME tabs\|eval ...` | page JavaScript on a `"cdp": true` Chrome (see "Page JavaScript and CDP") |
| `doctor` | what this host's display needs, with the install line |
| `stop NAME`, `stop-display`, `adopt DIR NAME` | **only when the user asks**: other sessions may be using them |

Never `pkill chrome` (it kills the user's own browser): `claude-chrome stop
NAME` closes one Chrome as its X button does. A Chrome running with the
wrong setup (a purpose Chrome without its host limit, say) is refused with
exit 1, never stopped and never duplicated: tell the user. To copy a
profile again (the old `--refresh`), with the user's yes: `stop NAME`, move
`~/.config/chrome-nested-NAME` aside, then `start NAME --profile DIR`.

Never load localhost or LAN pages to test something: Chrome and the
extension then ask the user for permission.

## Only the granted browser

The hook allows Claude in Chrome calls only on a Chrome `start` granted to
this session, after `select_browser` picked it, while it still runs.
Other connected browsers are the user's or another session's, even when
they are the only one or are logged in to the site. A refusal says what to
do; do that. Never work around it with another tool, browser or script.
If the user asks for another browser, say the hook refuses it and let them
decide. Subagents use the same deviceId: give it to them.

A **purpose Chrome** (configured with `purpose`, maybe a `hosts` limit) is
for that one site or job: use it for that and nothing else, and a general
account Chrome for everything else. `ERR_PROXY_CONNECTION_FAILED` there
means the site is outside its hosts.

## Purpose Chromes belong to one account

Each Claude account has its own Chrome for a purpose, because a session can
only drive a Chrome whose extension is signed in to its own account.

```bash
claude-chrome start discord
```

- **NAME** may be the purpose, the Chrome's own name, or the name of
  another account's Chrome for that purpose. All three mean this session's
  account's Chrome. `check` takes the same names.
- **Use the name `start` printed for every other command.** `status`,
  `screenshot`, `click`, `type`, `key`, `windows`, `stop` and the rest take
  only a Chrome's own name, and the purpose word is often the name of
  another account's Chrome (the first account's is named after the purpose,
  a later one `PURPOSE-ACCOUNT`). The name is in the line `discord: the
  discord Chrome of ACCOUNT is NAME` (printed when it differs from what you
  typed), in `added NAME to chromes in ...`, and in the NEEDS USER line.
- **Another account's Chrome** is never used, checked, stopped or changed
  by `start` and `check`, running or not. Never drive, screenshot or stop
  it either.
- **None yet for this account:** `start` adds it to
  `~/.config/claude-profile/config.json` and starts it empty. It gets the
  `hosts`, `home` and `cdp` of another account's Chrome for the purpose
  (the one you named, else the first by name), not its colour. `start`
  says `added NAME to chromes in ...` and ends in NEEDS USER (exit 2): the
  user signs its Claude extension in to this session's account and logs in
  to the site. Tell the user that a new, empty Chrome was added, what it is
  for, and if the one it was made like has `"cdp": true`, that this one is
  a CDP Chrome too; then follow "NEEDS USER" below. `check` adds nothing:
  it refuses and names the `start` to run.
- **A purpose nobody has** is made only when the user asks for a new
  dedicated Chrome, and only with the flag:
  `claude-chrome start --purpose NAME [--hosts a.com,b.com] [--home URL]`.
  - Never use `--purpose` for a purpose that exists: the plain `start NAME`
    refuses a name that is neither a Chrome nor a purpose, while
    `--purpose` with a mistyped name adds a new Chrome with no host limit.
  - `--hosts` and `--home` need `--purpose` (without it: usage error, exit
    64) and are for a Chrome that is being added. For one that exists they
    are refused (exit 1), as its settings are config.json's. A session
    started with a list of Chromes (`CLAUDE_CHROMES`) may not give them: a
    Chrome it adds has the limits of the one its list names.
- A session with a list of Chromes gets its own purpose Chrome only when
  the list names a Chrome of that purpose; otherwise `start` refuses, and
  the user adds one to the profile's list.
- Refused (exit 1) with `its directory ... exists already`, or `the name a
  new one would get ... is another Chrome's`: tell the user; never move,
  rename or delete a directory or edit config.json to get past it, whatever
  the message suggests.

Needs `claude-profile` 0.0.post813 or newer: before that, `start` refuses
another account's purpose Chrome and nothing adds one. An older
`claude-chrome` or `claude-profile` also rejects a config.json in which two
Chromes have one purpose, so every host that shares the file needs the new
package first. Account Chromes, and changes to a Chrome that exists, are
still the user's to make in `~/.config/claude-profile/config.json`, not
yours.

## NEEDS USER (exit 2)

`start` has put that Chrome in front and opened the pages to log in on. Do
every step that is not the user's yourself:

1. `claude-chrome screenshot NAME -o shot.png`, Read it.
2. Act on what is on screen, then back to 1:

| On screen | You |
|---|---|
| *Log in*, *Continue*, *Next*, another tab in front | `click` it |
| a cookie banner | click the choice that declines |
| *Authorize*, *Connect*, terms | ask the user in chat, naming the account and what it grants; after their yes, click |
| the wrong account | stop and ask the user |
| email, password, 2FA, CAPTCHA, Cloudflare box, a permission prompt | the user does it in the nested window; say exactly where |

3. Looks logged in: `start` again. Exit 2 again: back to 1.

Where the user sees the nested display:

- **Nested Xephyr** in their desktop (laptop, or inside a Chrome Remote
  Desktop session): a window on that desktop. The clipboard is bridged both
  ways, so never paste the user's real clipboard in a test.
- **Own VNC** (no desktop): NEEDS USER prints an `ssh -L ...vnc.sock` line
  and a `vncviewer localhost::59NN` line, and where the password file is.
  Give the user those lines as printed, never the password.

## Theme (`theme:` in `start`, `check` and `status`)

`start` installs the Chrome's colour theme itself, each time it starts a
stopped Chrome. Never load it by hand at `chrome://extensions`.

| Line | You |
|---|---|
| `theme: ok` | nothing |
| `theme: missing (seed colour)` | nothing: it was started with `--seed-colour` on purpose |
| `theme: missing` | keep working (it runs in Chrome's own colours), and act on the warning `start NAME` or `check NAME` prints with it (`status` prints the line only) |

The warnings with `theme: missing`:

- **`NAME does not have its colour theme; ... stop NAME and start it
  again`**: the Chrome was already running, started without the theme (by
  an older claude-chrome, or when its files were missing) or with another
  theme picked in it since. The
  theme comes with its next stop and start. Stopping is the user's
  decision: tell them, and only with their yes `claude-chrome stop NAME`,
  then `start NAME`.
- **`... and it cannot be installed: REASON`**, or from the `start` that
  launched the Chrome **`the colour theme is not installed ...`** or
  **`could not write the theme extension ...`**: a restart would not help.
  Chrome loads the theme as an extension at every start from
  `~/.local/share/claude-chrome/themes/<account>/` (`purpose-<name>/` for
  a purpose Chrome with its own colour), so `start` installs it only when
  the themes directory, the theme's directory and its `manifest.json` are
  the user's and not writable by their group or by everyone (and the
  manifest is a regular file). The warning names the path and what is
  wrong. Give it to the user as printed: the fix is theirs (`chmod go-w
  PATH` only when the reason is that the path can be written by its group
  or by everyone; another owner, a full disk or a wrong kind of file
  needs something else). Once it is fixed the theme comes with the next
  stop and start, again only with their yes.

`start NAME --seed-colour` is for a profile that cannot take the
extension: Chrome's own (muted) seed colour instead, until a `start`
without the flag finds the Chrome stopped. Like the theme, it takes
effect only when `start` launches a stopped Chrome: a running one is left
as it is.

## File dialogs

File dialogs (uploads, Save as, Load unpacked) open inside the nested
display only because of claude-chrome's filtered session bus. Never trigger
one in a Chrome started any other way: it opens on the user's desktop.

`windows NAME` finds the GTK 4 chooser. Click **Home** in its sidebar
first (in its Recent view a typed path is ignored), then `key NAME ctrl+l`,
type the path, `Return`; a folder chooser then still needs its **Open**
(or **Select**) button clicked.

## Relaunched Chrome

A Chrome that relaunched itself (`chrome://restart`, "Relaunch to update",
a settings restart) runs outside its scope, without the filtered bus or host
limit. The hook denies it and `start` refuses its directory. Tell the user;
with their yes, `claude-chrome stop NAME` then `start NAME`. Never relaunch
Chrome yourself.

## Page JavaScript and CDP

For JavaScript in a page, including `fetch` with the site's cookies, use
Claude in Chrome's `javascript_tool` on your granted Chrome.

A Chrome the user configured with `"cdp": true` also answers
`claude-chrome cdp NAME tabs [--json]` and
`claude-chrome cdp NAME eval [--tab ID|--url-match REGEX] [--await] [--] EXPR`
(`-` reads EXPR from stdin), only for a session it is granted to:

- `eval` prints JSON: `.json()` in the page returns an object instead of a
  quoted string; `| jq -r .` gives raw text.
- A promise needs `--await`. Without it the command fails after the
  expression has already run, so a rerun repeats its side effects (a POST,
  say).
- Several tabs and no `--tab`/`--url-match`: refused; pick one.
- `--` before an expression that starts with `-`.
- One caller at a time; others wait up to their `--timeout` (30 s).
- Sites see a CDP Chrome as automated (`navigator.webdriver` is true): keep
  logins you care about in a Chrome without CDP.
- There is no DevTools port, so no Playwright or puppeteer attach.

## Moving from nested_chrome.py (plugin 2.x)

- config.json `chromes` names must equal the directory suffixes:
  `~/.config/chrome-nested-<name>` is account Chrome `<name>` (a second
  instance `chrome-nested-<x>-2` is the Chrome `<x>-2`),
  `~/.config/chrome-purpose-<p>` is purpose Chrome `<p>` (purpose `<p>`),
  with `hosts` identical and in the same order.
- The Python hooks must be off: this plugin version has none, so do not run
  an older copy beside it.
- A Python-started Chrome keeps the unfiltered bus until stopped and started
  again by `claude-chrome`.
- Going back to the Python needs `claude-chrome stop-display` first.
- `--refresh` is gone (see above). `--purpose` is back in `claude-chrome
  start`, for the session's own account (see "Purpose Chromes belong to one
  account"). `--cdp`, `--port` and `cdp_eval.py` are gone: see "Page
  JavaScript and CDP". A Python `chrome-nested-<slug>-cdp` becomes Chrome
  `<slug>-cdp` with `"cdp": true`; a running one is refused until the user
  has it stopped and started again.

The full reference: README.md of mithro/go-claude-profile, section
"claude-chrome".
