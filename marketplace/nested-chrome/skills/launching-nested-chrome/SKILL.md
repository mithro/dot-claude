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

Not installed (`command not found`, or the hook says so)? Stop and ask the
user to install `claude-profile` from https://mith.ro/go-claude-profile
(or a GitHub release of mithro/go-claude-profile). Never use another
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
| `start [NAME]` | get a working, granted Chrome (also repairs a hung or suspended one) |
| `status [NAME]` / `check [NAME]` | what runs, deviceId, `theme: ok\|missing`, grants / revalidate and re-grant |
| `screenshot NAME -o shot.png [--window]` | see the nested display, then Read the PNG |
| `click NAME X Y [--window]`, `type NAME TEXT`, `key NAME ctrl+l Return` | drive Chrome's own UI (dialogs, `chrome://` pages); only NAME's windows |
| `windows NAME [--all]` | NAME's windows, topmost first, with geometry |
| `release NAME` | driving refused because a key or button is held, or Caps Lock is on |
| `setup NAME [--forget]` | show the setup pages again; `--forget` after the extension was reinstalled |
| `x NAME -- CMD...` | run another X program on the nested display with NAME in front |
| `doctor` | what this host's display needs, with the install line |
| `stop NAME`, `stop-display`, `close-chrome`, `adopt DIR NAME` | **only when the user asks**: other sessions may be using them |

## Only the granted browser

The hook allows Claude in Chrome calls only on a Chrome `start` granted to
this session, after `select_browser` picked it, while it still runs.
Other connected browsers are the user's or another session's, even when
they are the only one or are logged in to the site. A refusal says what to
do; do that. Never work around it with another tool, browser or script.
Subagents use the same deviceId: give it to them.

A **purpose Chrome** (configured with `purpose`, maybe a `hosts` limit) is
for that one site or job: use it for that and nothing else, and a general
account Chrome for everything else. `ERR_PROXY_CONNECTION_FAILED` there
means the site is outside its hosts. New Chromes are added by the user in
`~/.config/claude-profile/config.json`, not by you.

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

## Theme (`theme: missing`)

Load the colour theme once per Chrome, yourself:

1. `key NAME ctrl+l`, `type NAME chrome://extensions`, `key NAME Return`.
2. Screenshot; turn on Developer mode; click **Load unpacked**.
3. `windows NAME` finds the GTK 4 folder chooser. Click **Home** in its
   sidebar first (in its Recent view a typed path is ignored), then
   `key NAME ctrl+l`, type the theme directory `start` named, `Return`, Open.

File dialogs (Load unpacked, uploads, Save as) open inside the nested
display only because of claude-chrome's filtered session bus. Never trigger
one in a Chrome started any other way: it opens on the user's desktop.

## Relaunched Chrome

A Chrome that relaunched itself (`chrome://restart`, "Relaunch to update",
a settings restart) runs outside its scope, without the filtered bus or host
limit. The hook denies it and `start` refuses its directory. Tell the user;
with their yes, `claude-chrome stop NAME` then `start NAME`. Never relaunch
Chrome yourself.

## Moving from nested_chrome.py (plugin 2.x)

- config.json `chromes` names must equal the directory suffixes:
  `~/.config/chrome-nested-<name>` is account Chrome `<name>`,
  `~/.config/chrome-purpose-<p>` is purpose Chrome `<p>` (purpose `<p>`),
  with `hosts` identical and in the same order.
- The Python hooks must be off: this plugin version has none, so do not run
  an older copy beside it.
- A Python-started Chrome keeps the unfiltered bus until stopped and started
  again by `claude-chrome`.
- Going back to the Python needs `claude-chrome stop-display` first.
- `--cdp`, `--refresh`, `--purpose` and `cdp_eval.py` are gone.

The full reference: README.md of mithro/go-claude-profile, section
"claude-chrome".
