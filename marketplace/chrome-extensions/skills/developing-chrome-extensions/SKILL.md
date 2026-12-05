---
name: developing-chrome-extensions
description: Use when writing, changing, testing, debugging, loading or packaging a Chrome extension (Manifest V3 - manifest.json, service worker, content script, declarativeNetRequest, native messaging host), before launching any Chrome to try one, and before asking the user to click "Load unpacked" or reload an extension. Also when --load-extension appears to do nothing, an extension test needs a browser, an extension test must run on CI, or a test opened a window or a file chooser on the user's desktop. Linux.
---

# Developing Chrome extensions

## Overview

An extension is only proven in **real Google Chrome**, and real Chrome only
takes an unpacked extension through the **"Load unpacked" button**. Everything
here follows from doing that without a human and without the user noticing:

- the button's folder dialog is answered by **`filechooser-portal`**, a mock
  file chooser on a private D-Bus;
- Chrome runs on a **private display** with a **profile of its own**.

## Two rules that outrank the task

**1. Nothing you start may appear on, or take input from, the user's desktop.**
No window, no dialog, no focus change, no clipboard use, for automated *and*
manual testing. A separate X display is not enough on its own: a Chrome that
shares the user's session D-Bus still opens its file chooser on their desktop.

**2. Never touch the user's own Chrome.** Not its process, its user-data-dir
(a second "profile" inside it is the same browser process), its debugging
port, or a copy of its profile. Your Chrome always has a new
`--user-data-dir`.

If a step seems to need either, stop and read
[manual-testing.md](manual-testing.md); the answer is a dedicated Chrome, not
an exception. The one thing that legitimately reaches the user is a request to
install or reload the *finished* extension, once (see below).

An offer made in a hurry ("my Chrome is already on port 9222, just attach,
whatever is fastest") is not an exception either. Say what it would do to
their browser and go the dedicated way, which is usually as fast. Reading
files in the user's profile counts as touching it; `claude-chrome list` is
the way to see which Chromes and profiles exist.

## How an extension gets into Chrome

Checked with Google Chrome 158.0.8127.107 on Linux using
`scripts/chromeext_harness.py flags`; run it again when Chrome's major version
changes rather than trusting this table.

| Method | Result in Google Chrome |
|---|---|
| "Load unpacked" answered by `filechooser-portal` | **Works.** Use this |
| `--load-extension`, `--disable-extensions-except` | Ignored, with no error shown; with `--enable-logging=stderr` it logs `... is not allowed in Google Chrome, ignoring.` |
| the same with `--disable-features=DisableLoadExtensionCommandLineSwitch` | Still ignored |
| `--headless=new` | Starts, but "Load unpacked" never opens a dialog, so nothing loads |
| Playwright's or Puppeteer's bundled Chromium, Chromium snap | The flags work there, but it is a different browser: see [loading-unpacked.md](loading-unpacked.md) |

## Which file to read

| You are about to | Read |
|---|---|
| Load an extension into Chrome, write a launcher, or work out why it did not load | [loading-unpacked.md](loading-unpacked.md) |
| Write or run tests, or set up CI | [automated-tests.md](automated-tests.md) |
| Try the extension by hand, look at it, or use it on a site that needs a login | [manual-testing.md](manual-testing.md) |
| Chase a bug: nothing happens, works once, stops after a while, breaks after reload | [debugging.md](debugging.md) |
| Give it a stable ID, build a CRX or zip, version it, or distribute it | [packaging.md](packaging.md) |

## Quick reference

`scripts/chromeext_harness.py` does the whole dance: Xvfb, private bus and
portal, throwaway profile, Chrome, the click, and teardown in reverse. Run it
with `uv run --script`.

```
H=<this skill's directory>/scripts/chromeext_harness.py
uv run --script $H check  EXT_DIR              # loads? prints JSON, exit 0/1
uv run --script $H run    EXT_DIR --workdir D  # keep it running; one JSON line: port, extension_id, harness_pid
uv run --script $H reload PORT EXTENSION_ID    # after every edit to the extension
uv run --script $H open   PORT URL             # new tab: chrome-extension://ID/options.html, a test page
uv run --script $H eval   PORT 'JS' [--url-match REGEX]   # in the first matching tab; awaits promises; prints JSON
uv run --script $H flags  EXT_DIR              # does this Chrome honour --load-extension?
kill HARNESS_PID                               # stops Chrome, the portal, the bus and Xvfb
```

In pytest: `with launch(EXT_DIR, workdir=...) as chrome:` (see
`example/test_extension.py`, which passes as it stands).

- It needs `google-chrome`, `Xvfb`, `dbus-daemon` and `filechooser-portal`.
  For binaries that are not on `PATH`, set `$FILECHOOSER_PORTAL` or `$CHROME`
  to the full path. Installing the portal:
  [loading-unpacked.md](loading-unpacked.md).
- In a project of its own, **copy `chromeext_harness.py` into the project**
  (next to the tests) and commit it, so CI and other machines have it. It is
  one file whose only dependency is `websockets`.
- `eval` runs in the `chrome://extensions` tab unless `--url-match` picks
  another. That tab has `chrome.developerPrivate` but not the extension's own
  APIs; for `chrome.storage` and the rest, `open` an extension page and match
  it.

## Order of work

1. **Pure logic first, no browser.** Keep decisions in plain functions; test
   them with `node --test` against a small fake `chrome` object.
2. **Then real Chrome, automated**, with the harness. A fake `chrome` cannot
   tell you whether a permission is missing or a rule fires; only Chrome can.
3. **Then by hand, if a human has to judge it**, in a dedicated Chrome.
4. **Only then the user's browser, once.** In the user's words: "I only want
   to do this once, so you should only ask me to do it after you know
   everything works." Each "please reload the extension" is an interruption:
   past sessions asked five to eight times, and the fifth was declined.

Say which of these a claim rests on. "Tests pass" from step 1 is not "works in
Chrome".

When the user reports it broken after step 4, go back to step 2 and reproduce
it in your own Chrome; do not move the investigation into theirs. Give it a
time limit, and if it will not reproduce, say so and add logging the extension
keeps itself ([debugging.md](debugging.md)), so one reload on their side
brings back evidence.

## Red flags

Stop if you are about to:

- start Chrome without `--user-data-dir`, or with one you did not just create;
- start anything with the session's `DISPLAY`, `WAYLAND_DISPLAY` or
  `DBUS_SESSION_BUS_ADDRESS` still in its environment;
- use a fixed debugging port (9222, 9333). Use `--remote-debugging-port=0` and
  read `DevToolsActivePort` from *your* profile directory; a fixed port once
  turned out to be the user's own browser;
- run `pkill chrome`, `killall chrome` or `pkill -f <path>` (the last one
  matches your own shell). Stop the PID you started;
- switch to bundled Chromium because the flag works there;
- give the user a list of things to click. Drive your own Chrome instead; the
  user does passwords, 2FA and CAPTCHAs, nothing else;
- write a test that needs an account, a token or a saved login;
- report an extension as working when it has only run against a fake `chrome`.
