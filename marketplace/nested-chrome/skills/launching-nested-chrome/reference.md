# Nested Chrome: how it is set up

Background for changing the script or explaining it to the user. Not needed
to use a nested Chrome.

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
  missing one is taken from another local profile. Its stored data (Claude
  login, device ID) is never copied: two copies would be the same device. The
  user logs the extension in once per nested profile.
- Of the source profile's other extensions only the whitelist
  (`KEEP_EXTENSIONS`: Tampermonkey, uBlock Origin Lite) is kept; to keep
  another, add its ID there.
- A launch opens no pages: no pinned or previous tabs, even after a crash.
  The user ticks CAPTCHAs and logs in in the nested window.
- No match? Use `start --fresh` (empty profile). The user signs in there.
  Never fall back to a profile of another account.
- Profiles are `~/.config/chrome-nested-<account>[-cdp][-N]`; another one is
  made when the existing ones are running with the wrong setup. Only a Chrome
  proven hung (no answer on its own socket for 30 s) is ever restarted.
- Wrong-browser protection. `start` writes the session's grant; the plugin's
  `hooks/guard_browser.py` checks before every browser call that the granted
  Chrome runs, is connected and is Claude Code's saved default, since a session
  whose browser disconnects is otherwise moved to the saved default or to the
  only browser left. After a tab is listed or made it must be in that Chrome's
  session files. The hook fails closed and costs about 1 s per call.
- A new profile's ID is the one that goes and returns when its Chrome is
  restarted once. No tab is ever opened in a browser of unknown identity.
- The copy carries everything else in that profile: website logins, saved
  passwords and history. Say so to the user before copying.

## Rules

| Do | Why |
|---|---|
| Use the script's copies, never the real user-data-dir | Chrome ≥136 refuses `--remote-debugging-port` on the default dir, and a shared dir opens tabs in the user's running Chrome |
| Keep the default password store (no `--password-store=basic`) | Copied cookies are encrypted with the desktop keyring key; `basic` silently logs everything out |
| Leave `--ozone-platform=x11` and unset `WAYLAND_DISPLAY` | Otherwise Chrome opens on the Wayland desktop, not in Xephyr |
| Let the user type passwords; the clipboard bridge carries their paste both ways | Never ask for credentials in chat |
| Re-copy only with `start --refresh` | It deletes logins made inside the nested browser. To drop a copy by hand, delete both `~/.config/chrome-nested-<slug>` and `~/.cache/chrome-nested-<slug>` (Chrome's disk cache lives outside the user-data-dir) |
| Never start the copy by hand or allow Chrome sign-in in it | With sign-in allowed, a scrubbed copy that finds Google web logins calls Google's `/Logout` with the cookies it shares with the real profile (seen in testing against a fake server) |
| Stop with `stop`, only when the user asks | Never `pkill chrome` - that kills the user's browser |
| Leave the nested display open; `stop-display` only when the user asks | It is started once and shared by all nested Chromes. Closing and reopening it pops a window up on the user's desktop |
| Never load localhost or LAN pages in it to test something | Chrome and the extension ask the user for permission. Any new site asks too, and answering is the user's job |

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
- **Typing lost right after launch.** Wait for the page to load and click
  into the field again before concluding paste is broken.
