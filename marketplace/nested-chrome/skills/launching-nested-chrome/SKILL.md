---
name: launching-nested-chrome
description: Use when an agent needs its own Chrome to drive a website (with the Claude in Chrome extension or X input and screenshots) on a Linux desktop without disturbing the user's Chrome, using the Chrome profile of the Claude account Claude Code is logged into - e.g. portals needing the user's login, sites where the user must sign in or paste a password, or when remote debugging is refused on the default profile.
---

# Launching a nested Chrome

## Overview

Run a second Chrome on its own Xephyr X display, using a **copy** of the
Chrome profile of the Claude Code account. The user sees one
window they can click and paste into; nothing else touches their desktop,
their real profile or Chrome sync.

`nested_chrome.py` (next to this file) does all of it. Read its `--help`
before improvising: each flag and exclusion fixes a real failure.

Two independent parts:

- **The nested display**: one Xephyr, started if missing, then left running.
- **The Chromes in it**: one per account. `start` reuses the running one if
  its setup is right, replaces it if not (same profile, logins stay, open
  tabs go), and otherwise starts one. Always call `start`; it is safe to
  repeat. Leave Chrome running when done: other sessions may be using it.

## Quick reference

```bash
S=<this skill dir>/nested_chrome.py
uv run python -I $S profiles              # * marks the profile to copy
uv run python -I $S start https://site/   # prints DISPLAY, then the validated deviceId
uv run python -I $S check                 # validate again, e.g. after the user logged in
uv run python -I $S status
uv run python -I $S stop                  # stops Chrome only
DISPLAY=:<n> import -window root -resize 60% shot.png   # look at it
```

## Choosing the profile

- The Claude account is `claude auth status` → `email`.
- `profiles` shows the Google account each Chrome profile is signed in to.
  `start` copies the profile signed in as the Claude account. Only if there
  is none does it use the profile **named** after the account (one signed in
  as somebody else never matches by name; `--profile DIR` overrides).
- Before Chrome first opens the copy, the script removes its Chrome sign-in
  and sync identity (tokens, account prefs, sync and push data). Nested
  Chrome runs with sync and Chrome sign-in off. Website logins stay.
- The match is on the Google account. Which Claude account the extension is
  signed in to is not checked; confirm after launch.
- `start` installs and enables the Claude in Chrome extension in every nested
  profile, even if it is missing or turned off in the source profile. A
  missing one is taken from another local profile, code only, so its Claude
  login is not: the user signs in to it in the nested window.
- Of the source profile's other extensions only the whitelist
  (`KEEP_EXTENSIONS`: Tampermonkey, uBlock Origin Lite) is kept; to keep
  another, add its ID there.
- Every start opens only the URLs given: no pinned or previous tabs, even
  after a crash. The user ticks CAPTCHAs and logs in in the nested window.
- No match? Use `start --fresh` (empty profile). The user signs in there.
  Never fall back to a profile of another account.
- The copy carries everything else in that profile: website logins, saved
  passwords and history. Say so to the user before copying.

## Rules

| Do | Why |
|---|---|
| Use the script's copy (`~/.config/chrome-nested-<account>`), never the real user-data-dir | Chrome ≥136 refuses `--remote-debugging-port` on the default dir, and a shared dir opens tabs in the user's running Chrome |
| Keep the default password store (no `--password-store=basic`) | Copied cookies are encrypted with the desktop keyring key; `basic` silently logs everything out |
| Leave `--ozone-platform=x11` and unset `WAYLAND_DISPLAY` | Otherwise Chrome opens on the Wayland desktop, not in Xephyr |
| Let the user type passwords; the clipboard bridge carries their paste both ways | Never ask for credentials in chat |
| Re-copy only with `start --refresh` | It deletes logins made inside the nested browser. To drop a copy by hand, delete both `~/.config/chrome-nested-<slug>` and `~/.cache/chrome-nested-<slug>` (Chrome's disk cache lives outside the user-data-dir) |
| Never start the copy by hand or allow Chrome sign-in in it | With sign-in allowed, a scrubbed copy that finds Google web logins calls Google's `/Logout` with the cookies it shares with the real profile (seen in testing against a fake server) |
| Stop with `stop` | Never `pkill chrome` - that kills the user's browser |
| Leave the nested display open; `stop-display` only when the user asks | It is started once and shared by all nested Chromes. Closing and reopening it pops a window up on the user's desktop |
| Never load localhost or LAN pages in it to test something | Chrome and the extension ask the user for permission. Any new site asks too, and answering is the user's job |
| Take the CDP port from `start` or `status`, every time | Chrome picks a free port per start. A guessed or remembered port may belong to another browser, and `cdp_eval.py` would run there with its cookies |

## Driving it

- **Claude in Chrome**: call `select_browser` with the `deviceId` that
  `start` prints. `start` has proven that this device is the Chrome it
  launched: it opens a blank tab through the extension, finds it in that
  Chrome's session files and closes it (about 40 s; exit 2 if it fails, with
  Chrome left running). It loads no page, as each site needs the user's OK. Never pick a device from `list_connected_browsers` by guess.
- **X input and screenshots** for what the extension cannot do:
  `DISPLAY=:<n> import -window root shot.png`, then `DISPLAY=:<n> xdotool
  mousemove X Y click 1` / `type` / `key`. Always set DISPLAY to the nested
  display, or the events go to the user's own desktop. No window manager
  runs in Xephyr, so `xdotool windowactivate` fails: click instead.
- **The user** ticks CAPTCHAs and types passwords in the nested window.
  Never do either with the tools above.
- **CDP** is off. `start --cdp` turns it on for `cdp_eval.py --port <port>
  --url site 'document.title'`; ask the user first. The port has no password,
  and sites then see `navigator.webdriver = true`.

## Common mistakes

- **Testing paste with the user's real clipboard.** The nested window is
  on their screen; pasting shows whatever they copied. Ask the user to copy
  a harmless word and paste it. Automated test only with their OK: save the
  clipboard (check `xclip -o -t TARGETS`; it may be an image), use a dummy
  string, restore after `stop`.
- **Forgetting what the bridge exposes.** It carries text only, both ways:
  a password the user copies sits in the nested clipboard where the agent
  can read it, and a copy inside the nested window replaces the user's
  clipboard. With `--cdp`, any local process can control the browser.
- **Logins missing after the first copy.** The profile is copied while the
  real Chrome may be writing it (`start` warns when it is running). If the
  nested browser comes up logged out, close the real Chrome and run
  `start --refresh`.
- **Nested browser missing from `list_connected_browsers`.** Open the Claude
  extension in the nested window. If it shows *Log in*, the user logs it in
  there (the extension's login does not reliably survive copying), then run
  `check`.
- **Typing lost right after launch.** Wait for the page to load and click
  into the field again before concluding paste is broken.
