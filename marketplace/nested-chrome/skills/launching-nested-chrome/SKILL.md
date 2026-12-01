---
name: launching-nested-chrome
description: Use when a website must be driven with the Claude in Chrome tools and no deviceId for this session is known yet, no browser is connected, several are connected and it is unclear which to select, a browser call was refused by a hook, or the selected browser stopped responding (timeouts, disconnected, not in list_connected_browsers). Linux desktops only.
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
`mcp__claude-in-chrome__select_browser`. Then work with the normal
mcp__claude-in-chrome__ tools.

## When to run `start`

| Situation | Next call |
|---|---|
| No deviceId known in this session | `start`, then `select_browser` |
| deviceId known, any page to open, read or click | the mcp__claude-in-chrome__ tool itself |
| Calls on the deviceId time out, or it is disconnected | `start`, then `select_browser` with the ID it prints |
| A hook refused a call | what it says: `select_browser`, or `start` and then `select_browser` |
| Work finished | `tabs_close_mcp` for your own tabs; Chrome and the display stay running |

`start` takes no URL. Open pages with `navigate`.

## Which kind

- **General purpose** (plain `start`): a copy of the user's profile. The default.
- **Single purpose** (`start --purpose <name>`): a separate profile that holds
  only the logins of one site or job, e.g. `discord`. `status` lists them as
  `chrome-purpose-<name>`. If the task is about what one is named after, use it
  and never a general one; use it for nothing else. A task that needs both runs
  `start` again, with or without `--purpose`, and selects the ID it prints.
- `ERR_PROXY_CONNECTION_FAILED` there means that the site is outside the profile's
  hosts: use the general one for it, or ask the user to add it.
- Create a single-purpose profile (`--purpose <name> --fresh`) only when the user
  asks for one. Never `stop` one unasked: its logins exist nowhere else.

## Only that browser

`start` grants this session exactly one deviceId. Other connected browsers are
the user's own or another session's, also when they are the only one left,
carry a fitting name, or are logged in to the site you need. A hook refuses
them; a refusal says what to do next, so do that. Do not work around it with
another tool, browser or script. If `start` cannot give you a browser, stop and
tell the user why. If the user asks for another browser, say the hook
refuses it and let them decide.

Subagents use the same granted browser: give them its deviceId.

## What `start` does

| It finds | It does |
|---|---|
| a working Chrome | returns its deviceId |
| a stopped or crashed profile | starts it and validates the extension |
| a Chrome that stopped responding | fixes it: resumes, reopens its window, restarts it on the same profile if proven hung |
| a Chrome with the wrong setup | leaves it alone and uses another profile |
| no general-purpose profile | makes one |
| no such single-purpose profile, or it runs with the wrong setup | exit 1; ask the user |
| a login missing | exit 2, `NEEDS USER` |

Other sessions may be using any Chrome that runs. Run `stop` or
`stop-display` only when the user asks for it.

## `NEEDS USER` (exit 2): set it up with the user

`start` has brought that Chrome to the front of the nested display and opened
the pages to log in on. Do every step yourself
that is not the user's:

1. `nested_chrome.py x <name> import -window root shot.png` (name from the
   message) and read it. Never set DISPLAY by hand.
2. Take the next step by what is on screen, then back to 1:

| On screen | You |
|---|---|
| another tab in front, *Log in*, *Continue*, *Next* | click it: `x <name> xdotool mousemove X Y click 1` |
| a cookie banner | click the choice that declines |
| *Authorize*, *Connect*, accept terms | ask the user in chat, naming the account and what it grants; after their yes, click it |
| the wrong account | stop and ask the user |
| email, password, 2FA code, CAPTCHA or Cloudflare box | the user does it in the nested window; say exactly where |
| the extension or Chrome asks to allow something (a site, microphone) | the user answers it in the nested window |

3. Once it looks logged in, run `start` again. Exit 2 again: back to step 1.

If the user closed the pages, run `setup`; if they reinstalled the extension,
`setup --forget`.
A screenshot that shows the extension logged in as another account, an error
or a blank page: report it and debug that Chrome. Never switch to another
browser from `list_connected_browsers` instead.

## What the tools cannot do

- **The user** ticks CAPTCHAs, types passwords and answers permission prompts
  in the nested window, whichever tools are at hand. Everything else is yours.
- **Outside the page** (Chrome dialogs): `nested_chrome.py x <name>
  import -window root shot.png`, or `... x <name> xdotool mousemove X Y click 1`.
  It puts that Chrome in front on its own display, so input cannot reach the
  user's desktop or another nested Chrome.
- **CDP**: `start --cdp`, after asking the user, gives a separate Chrome for
  `cdp_eval.py --port <printed port>`. Its port has no password, and sites see
  `navigator.webdriver = true`.

Tests must not paste the user's real clipboard (a bridge shares it with the
nested display) or load localhost or LAN pages (these ask for permission).

See reference.md for profiles, what is copied, and why.
