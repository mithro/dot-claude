---
name: launching-nested-chrome
description: Use when a website must be driven with the Claude in Chrome tools and no deviceId for this session is known yet, no browser is connected, several are connected and it is unclear which to select, or the selected browser stopped responding (timeouts, disconnected, not in list_connected_browsers). Linux desktops only.
---

# Getting a nested Chrome

Agents share Chromes that are like the user's normal one (a copy of the Claude
account's profile) but never disturb it: they run in a nested X display, so
no window, tab or "is debugging this browser" bar appears where the user is
working or typing. This skill answers one question: **which deviceId should
this session use?**

```bash
uv run python -I <this skill dir>/nested_chrome.py start
```

It ends with `deviceId=<id>`, proven to work (3 to 45 s). Pass that to
`mcp__claude-in-chrome__select_browser`. Then forget this skill and work with
the normal mcp__claude-in-chrome__ tools.

## When to run `start`

| Situation | Next call |
|---|---|
| No deviceId known in this session | `start`, then `select_browser` |
| deviceId known, any page to open, read or click | the mcp__claude-in-chrome__ tool itself |
| Calls on the deviceId time out, or it is disconnected | `start`, then `select_browser` with the ID it prints |
| Work finished | `tabs_close_mcp` for your own tabs; Chrome and the display stay running |

`start` takes no URL. Open pages with `navigate`.

## What `start` does

| It finds | It does |
|---|---|
| a working Chrome | returns its deviceId |
| a stopped or crashed profile | starts it and validates the extension |
| a Chrome that stopped responding | fixes it: resumes, reopens its window, restarts it on the same profile if proven hung |
| a Chrome with the wrong setup | leaves it alone and uses another profile |
| no profile | makes one |
| a login missing | exit 2, `NEEDS USER` |

Other sessions may be using any Chrome that runs. Run `stop` or
`stop-display` only when the user asks for it.

## `NEEDS USER` (exit 2): set it up with the user

`start` has brought that Chrome to the front of the nested display and opened
the pages to log in on. Work through it together:

1. `DISPLAY=:<n> import -window root shot.png` and read it.
2. Tell the user what is on screen and the one thing to do next (tick the
   Cloudflare box, log in to claude.ai, click *Log in* in the extension,
   answer a permission prompt). These clicks are the user's, never yours.
3. When they are done, run `start` again. Exit 2 again: back to step 1.

If the user closed the pages or reinstalled the extension, run `setup`.
A screenshot that shows the extension logged in as another account, an error
or a blank page: report it and debug that Chrome. Never switch to another
browser from `list_connected_browsers` instead.

## What the tools cannot do

- **The user** ticks CAPTCHAs, types passwords and answers permission prompts
  in the nested window, whichever tools are at hand.
- **Outside the page** (Chrome dialogs): with the DISPLAY=:<n> that `start`
  prints, `import -window root shot.png` and `xdotool mousemove X Y click 1`.
  Without that DISPLAY the input goes to the user's own desktop.
- **CDP**: `start --cdp`, after asking the user, gives a separate Chrome for
  `cdp_eval.py --port <printed port>`. Its port has no password, and sites see
  `navigator.webdriver = true`.

Tests must not paste the user's real clipboard (a bridge shares it with the
nested display) or load localhost or LAN pages (these ask for permission).

See reference.md for profiles, what is copied, and why.
