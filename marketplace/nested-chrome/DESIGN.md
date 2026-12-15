# nested-chrome: how it works

Agent Chromes on a nested display, so nothing they do reaches the user's
desktop, and a hook so a session drives only the Chrome it was given.

Since 3.0.0 the plugin is thin: the work is done by `claude-chrome`, from
the `claude-profile` package (https://mith.ro/go-claude-profile, source
mithro/go-claude-profile). Its README, section "claude-chrome", and
`docs/superpowers/specs/2026-12-05-claude-chrome-design.md` there are the
design.

## What is here

- `skills/launching-nested-chrome/SKILL.md`: how an agent gets, selects
  and sets up a Chrome with `claude-chrome`.
- `hooks/hooks.json`: every Claude in Chrome and Playwright `browser_*` call
  (PreToolUse, `onFailure: block`), the result of `select_browser`
  (PostToolUse) and SessionStart go to `hooks/guard.sh`.
- `hooks/guard.sh`: execs `claude-chrome guard`, which reads the event and
  decides. When `claude-chrome` is not on `PATH` it fails closed: PreToolUse
  is denied with the install hint, SessionStart adds the hint as context,
  and PostToolUse is a visible error. A guard bug exits 1, which
  `onFailure: block` turns into a refusal.
- `hooks/test_guard.py`: the wiring and the missing-binary case; with
  `claude-chrome` installed (or `CLAUDE_CHROME_TEST_BIN` set) also the real
  guard against an empty fake home.

## 3.0.0: breaking change

- `nested_chrome.py`, `grants.py`, `cdp_eval.py` and the Python guards are
  removed; install `claude-profile` first.
- Chromes are named in `~/.config/claude-profile/config.json` (`chromes`);
  Chromes made by the Python keep working when their names equal the
  directory suffixes. See "Moving from nested_chrome.py" in the
  go-claude-profile README.
- No `--cdp`/`--port` and no TCP DevTools port: CDP is opt-in per Chrome
  (`"cdp": true`) and used through `claude-chrome cdp NAME tabs|eval`.
  No `--refresh`; purpose Chromes are configured, not created with
  `--purpose` (until 3.1.0, below).
- Going back to 2.x needs `claude-chrome stop-display` first.

## 3.1.0: purpose Chromes per account

- `claude-profile` 0.0.post813 lets each account have its own Chrome for a
  purpose: `claude-chrome start PURPOSE` (or `--purpose`) means the
  session's account's, and adds it to config.json when the account has
  none. The skill says so, and no longer says that every new Chrome is
  added by the user. Nothing in the hook changed: it works from grants.
