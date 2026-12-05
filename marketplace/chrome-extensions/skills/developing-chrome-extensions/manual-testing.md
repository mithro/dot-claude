# Trying an extension by hand

Read this before poking at an extension yourself, and before asking the user
to look at anything.

"Manual" does not relax the rules: no window on the user's desktop, and not
the user's Chrome. Pick by what the check needs.

| The check needs | Use | The user sees |
|---|---|---|
| You, looking at pages, consoles and storage | **A. Harness Chrome** | Nothing |
| A site login, a human's eyes, or a real keyring | **B. Dedicated Chrome from `claude-chrome`** | One nested window, which you announce first |
| The user's real browsing | **C. The user's Chrome**, once, at the end | A request to install |

## A. Your own invisible Chrome (the default)

```
H=<this skill's directory>/scripts/chromeext_harness.py
uv run --script $H run EXT_DIR --workdir tmp/chrome > tmp/chrome.json &
```

`tmp/chrome.json` gets one line when the extension is loaded:
`port`, `extension_id`, `cdp_http`, `display`, `profile`, `pid` (Chrome) and
`harness_pid`. Wait for the line; do not sleep.

| To | Do |
|---|---|
| Pick up an edit | `uv run --script $H reload PORT ID`, then reload the pages it runs on. The ID and storage survive a reload; the extension's own open pages are closed by it, so open them again |
| Open a page | `uv run --script $H open PORT URL`: the options page, the popup's HTML file, a test page |
| Run JavaScript in a tab | `uv run --script $H eval PORT 'EXPR' --url-match REGEX` (default tab: `chrome://extensions`). A promise is awaited; the value is printed as JSON |
| Use `chrome.*` as the extension | `open PORT chrome-extension://ID/manifest.json` (or the options page), then `eval ... --url-match '^chrome-extension://ID/'` |
| Show a content script on a site you cannot reach | Attach Playwright with `connect_over_cdp(cdp_http)` and `route` the site's URL to a saved copy, as in the tests |
| See errors Chrome recorded | `eval PORT 'chrome.developerPrivate.getExtensionsInfo().then(x => x.find(e => e.id === "ID"))'` and read `manifestErrors`, `runtimeErrors` |
| Look at it | Attach Playwright with `connect_over_cdp(cdp_http)` and `page.screenshot(path=...)`; then read the PNG |
| Watch the service worker console | Playwright: `context.service_workers` (pick yours by ID: Chrome's built-in extensions are listed too), `worker.on("console", ...)`. After a reload it is a new worker: fetch it again |
| Stop | `kill HARNESS_PID` (from the JSON). Everything it started goes with it |

A popup opened as a tab is not quite the popup: `chrome.tabs.query({active:
true, currentWindow: true})` then returns the popup's own tab. Keep that in
mind when a bug is about "the current tab".

Limits: the profile has no logins and uses `--password-store=basic`, so it is
for pages you can serve or fake. `navigator.webdriver` is `true` in a Chrome
with a debugging port, and Cloudflare-protected sites (claude.ai among them)
did not let such a browser in.

## B. A dedicated Chrome that a person can see: `claude-chrome`

`claude-chrome` (from the `claude-profile` package, `mithro/go-claude-profile`)
runs agent Chromes on one **nested display** with their own profiles under
`~/.config/chrome-purpose-NAME`. A *purpose Chrome* starts empty and is the
right place for an extension that must be tried against a real, signed-in
site. Check the host first: `claude-chrome doctor`, `claude-chrome status`.

**It is not invisible.** On a desktop the nested display is a Xephyr window.
It appears when the display first starts and then stays; Chromes come and go
inside it. Before the first `start`, run `claude-chrome status`: if the
display is stopped, tell the user a window is about to open. Never
`stop-display` and start again to "reset" things: reopening that window is
exactly the disturbance the user complained about ("The nested server should
be started once and left open").

### Setting one up

1. **The user adds it** to `~/.config/claude-profile/config.json`; agents do
   not edit that file. Ask for an entry like:

   ```json
   "chromes": { "ext-dev": {"purpose": "ext-dev", "account": "<this session's Claude account>"} }
   ```

   `account` is required and must be the account `claude auth status`
   reports. Leave out `hosts`: with it, every other host, loopback included,
   is sent to a dead proxy.
2. `claude-chrome start ext-dev`. Exit 0 is ready; exit 1 is refused, and the
   message names the fix; **exit 2 is NEEDS USER**: the Chrome is running and
   in front on the nested display, waiting for a person to sign the Claude
   extension in. A new purpose Chrome always does this once. Report it and
   what the user has to do; do not retry in a loop.
3. Driving it needs no Claude sign-in: `screenshot`, `click`, `type`, `key`
   and `windows` act on a running Chrome on the nested display and never on
   the desktop. (This is from reading claude-chrome's source, not from a run;
   if they refuse after exit 2, the sign-in has to happen first.)

### Loading the extension into it

A purpose Chrome runs on a *filtered* session bus (keyring and portal
settings only), not a private one, so `filechooser-portal` is not in play.
Chrome falls back to its own GTK folder dialog, which opens inside the nested
display. Drive it; this sequence was worked out on Chrome 156 with GTK 4.22:

```
claude-chrome key ext-dev ctrl+l
claude-chrome type ext-dev 'chrome://extensions'      # typed: the command line ignores chrome:// URLs
claude-chrome key ext-dev Return
claude-chrome screenshot ext-dev -o tmp/ext.png       # read it; find the toggle and the button
claude-chrome click ext-dev X Y                       # Developer mode, if it is off
claude-chrome click ext-dev X Y                       # Load unpacked
claude-chrome screenshot ext-dev -o tmp/chooser.png   # the dialog "Select the extension directory."
claude-chrome click ext-dev X Y                       # "Home" in its sidebar: in the Recent view a typed path is ignored
claude-chrome key ext-dev ctrl+l
claude-chrome type ext-dev '/abs/path/to/extension'
claude-chrome key ext-dev Return
claude-chrome screenshot ext-dev -o tmp/loaded.png    # confirm the card is there, with no Errors button
```

- Take the coordinates from the screenshot you just made, every time. They
  change with Chrome's version and the window size.
- Escape closes the dialog's location bar, not the dialog.
- The extension stays installed across restarts of that Chrome (it was
  closed with `claude-chrome stop`, which closes it as its X button does).
- After an edit: screenshot `chrome://extensions`, click the card's reload
  arrow, reload the page under test.
- Do it yourself. The user's response to being handed a click list was: "Why
  are you being lazy? Why couldn't you have done the clicking and screenshot
  capture using xdotool?"

### What the user does there

Passwords, 2FA, CAPTCHAs, and agreeing to use an account. Ask for exactly
that, say which window, and wait. Never type a password yourself, and never
paste: the nested display's clipboard is bridged to the desktop, so a paste
test puts the user's real clipboard into a page.

### Other things to know

- `claude-chrome stop NAME` and `adopt` are for when the user asks.
- A purpose Chrome has no DevTools port. With `"cdp": true` in its config
  entry (the user's edit again) `claude-chrome cdp NAME eval` can run
  JavaScript in a tab, once `start` has succeeded for this session; Playwright
  cannot attach.
- Do not open `localhost` or LAN addresses in a visible Chrome as a check:
  Chrome shows a local-network permission prompt. Use an ordinary public page.
- A Chrome that restarts itself (`chrome://restart`, "Relaunch to update")
  leaves claude-chrome's control and is refused afterwards; close it with
  `claude-chrome stop NAME` and start it again.
- If the extension has a native messaging host, its manifest goes in
  `<user-data-dir>/NativeMessagingHosts/`, here
  `~/.config/chrome-purpose-NAME/NativeMessagingHosts/`
  ([debugging.md](debugging.md)).

## C. The user's own Chrome

Only for the last step, when A and B have shown it works, and only by asking:
you never load, reload or inspect anything in the user's browser yourself.

- Ask once, with everything in one message: the folder to load, what they
  should see, and the one thing you need back (the ID shown on the card, or
  "it works").
- If the folder will move or be renamed, do that first: a new path is a new
  extension ID and empty storage, unless the manifest has a `key`.
- Batch changes. A request to reload after each fix is the pattern users
  refuse.
- **When the source folder is already loaded in the user's Chrome**, your
  edits are live there: popup and options files are read on every open,
  content scripts on every page load, and only the manifest and the service
  worker wait for a reload. Work in a git worktree or a copy, verify there,
  and bring the change over when it is done. (A copy has a different path, so
  a different ID and empty storage unless the manifest has a `key`.) The
  harness also makes Chrome write `_metadata/` into the folder it loads.
- A bug that only happens in the user's profile (their data, their other
  extensions, a managed work profile) may not reproduce in an empty one. Try
  the likely differences first: empty storage on first run, a permission the
  first profile was granted, many windows, tabs restored but never loaded.
  If it still does not reproduce, say so plainly rather than guessing.
- A check that depends on the user doing something in their browser tends not
  to happen at all (one install step sat undone for two months). If a result
  matters, find a way to get it from A or B.
