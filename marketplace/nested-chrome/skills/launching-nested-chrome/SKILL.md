---
name: launching-nested-chrome
description: Use when a website must be driven with the Claude in Chrome tools and no deviceId for this session is known yet, no browser is connected, several are connected and it is unclear which to select, or the selected browser stopped responding (timeouts, disconnected, not in list_connected_browsers). Linux desktops only.
---

# Getting a nested Chrome

Agents share Chromes that run in a nested X display, apart from the user's
own browser, with a copy of the Claude account's Chrome profile. This skill
answers one question: **which deviceId should this session use?**

```bash
uv run python -I <this skill dir>/nested_chrome.py start
```

It finds a working Chrome or launches one (3 to 45 s), proves that its Claude
extension works, and ends with `deviceId=<id>`. Pass that to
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

## If `start` exits 2

The extension is not logged in. Ask the user to open the Claude extension in
the nested window named in the message and log in, then run `start` again.

## Sharing

Other sessions may be using any Chrome that runs, so `start` closes none: if
one has the wrong setup or stopped responding, it makes another profile and
launches that. The user logs the extension in once per new profile. Run
`stop` or `stop-display` only when the user asks for it.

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
