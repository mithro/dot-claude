# Loading an unpacked extension into Google Chrome

Read this before writing anything that starts Chrome with an extension in it.

## Why the button, and why a mock file chooser

Google Chrome (the branded build) no longer accepts an unpacked extension from
its command line. The only way left that needs no enterprise policy and no
signed package is the "Load unpacked" button on `chrome://extensions`, which
opens a folder dialog. On Linux Chrome does not draw that dialog: it asks
`org.freedesktop.portal.FileChooser` over the session D-Bus. So:

```text
   your Chrome                           filechooser-portal
  ┌──────────────────┐  OpenFile()   ┌─────────────────────────┐
  │ "Load unpacked"  │ ────────────► │ org.freedesktop.portal  │
  │ clicked over CDP │ ◄──────────── │ .Desktop, on a private  │
  └──────────────────┘  Response:    │ dbus-daemon             │
                        file:///ext  └─────────────────────────┘
```

`filechooser-portal --isolated-bus /abs/ext` starts a private `dbus-daemon`,
owns the portal name on it and answers every file dialog with that path. A
Chrome whose `DBUS_SESSION_BUS_ADDRESS` is that bus loads the folder as if a
person had picked it. The private bus is also what keeps the dialog off the
user's desktop.

## What does not work

Evidence is from session logs and from re-running on Chrome 158.0.8127.107
(2026-12-05). "Seen" names the Chrome versions where it was observed.

| Method | What happens | Seen |
|---|---|---|
| `--load-extension=DIR` (with or without `--disable-extensions-except`) | Ignored without an error. No extension, no `chrome-extension://` target. With `--enable-logging=stderr`: `WARNING:...extension_service.cc] --load-extension is not allowed in Google Chrome, ignoring.` (158 names `--disable-extensions-except` in the same message) | 148, 152, 156, 158 |
| adding `--disable-features=DisableLoadExtensionCommandLineSwitch` | Still ignored | 156, 158 |
| adding `--enable-unsafe-extension-debugging` | Still no extension | 148 |
| CDP `Extensions.loadUnpacked` over `--remote-debugging-port` | `Protocol error (Extensions.loadUnpacked): Method not available.` Over `--remote-debugging-pipe` it was never tried | 148 |
| `--headless=new` | Chrome runs and the button is there, but clicking it sends no `OpenFile`; nothing loads | 158 |
| Chrome's own GTK dialog, driven with xdotool | Possible but brittle: fixed click coordinates per Chrome version, and GTK 4 ignores a typed path until "Home" is clicked. Only worth it where the portal cannot be used ([manual-testing.md](manual-testing.md)) | 156 |
| Bundled Chromium / Chrome for Testing (Playwright, Puppeteer), Chromium snap | `--load-extension` works. But it is not the user's browser: a different version (a profile made by newer Chrome crashed it), no Google sign-in (cookies copied in were rejected), and the snap could not find a native messaging host. Passing there has not shown the extension works in Chrome | 146 snap, 156 bundled |
| Enterprise policy (`ExtensionInstallForcelist`), editing `Preferences` to register the extension | Not tried for unpacked extensions in any session. Policy needs a packed, hosted CRX and root; see [packaging.md](packaging.md) | - |

A `chrome://` URL on Chrome's command line is also ignored (158 opens the new
tab page): navigate to `chrome://extensions` over CDP after start.

## The recipe

`scripts/chromeext_harness.py` implements this; read it before writing your
own. The order matters.

1. **Xvfb** on a free display (`Xvfb -displayfd FD -screen 0 1280x900x24
   -nolisten tcp`; it writes the display number to FD). Not Xephyr, which is a
   window on the desktop. Not headless.
2. **Portal**, and wait for it. Chrome probes the portal when it starts; a
   portal that comes up later is never used.

   ```
   $ filechooser-portal --isolated-bus -v --log portal.log /abs/path/to/extension
   DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/dbus-XXXX,guid=...
   FILECHOOSER_PORTAL_READY
   ```

   Those two lines are all it writes to stdout; logs go to stderr. Read both
   lines before going on (`--ready-fd N` is the alternative).
3. **Profile**: a new directory. Write `Default/Preferences` containing
   `{"extensions": {"ui": {"developer_mode": true}}}` before Chrome starts, so
   the Load unpacked button exists. (Or click `#devMode` once it is running.)
4. **Chrome**, with an environment that has `DISPLAY` set to the Xvfb,
   `DBUS_SESSION_BUS_ADDRESS` set to the portal's bus, and `WAYLAND_DISPLAY`
   and `XAUTHORITY` removed:

   ```
   google-chrome --user-data-dir=NEW_DIR --ozone-platform=x11 --password-store=basic \
     --no-first-run --no-default-browser-check --disable-sync \
     --remote-debugging-port=0 about:blank
   ```

   No `GTK_USE_PORTAL` or `XDG_CURRENT_DESKTOP` is needed: it loads with
   nothing but `PATH` and `HOME` set (checked with `env -i`).
5. **Port**: read line 1 of `NEW_DIR/DevToolsActivePort`. That file being in
   your directory is the proof the port is yours.
6. **Click**, in the `chrome://extensions` tab:

   ```js
   document.querySelector('extensions-manager').shadowRoot
     .querySelector('extensions-toolbar').shadowRoot
     .querySelector('#loadUnpacked').click()
   ```

7. **Verify** by asking Chrome, from the same tab, until your path appears:

   ```js
   chrome.developerPrivate.getExtensionsInfo({includeDisabled: true})
     .then(infos => infos.map(i => ({id: i.id, name: i.name, path: i.path, state: i.state})))
   ```

   Match on `path`: a new profile already lists Chrome's own component
   extensions. Do not read names out of the page's shadow DOM; that returned
   an empty list on Chrome 156 while the extension was loaded.
8. **After an edit**: `chrome.developerPrivate.reload(id, {failQuietly: false})`
   from that tab (`chromeext_harness.py reload PORT ID`). The portal is not
   asked again. Then reload any page whose content script you changed.
9. **Teardown**: Chrome, then the portal (SIGTERM; it stops its own
   `dbus-daemon`), then Xvfb. Each by the PID you started.

## Installing `filechooser-portal`

It is one static binary (`mithro/go-filechooser-portal-mock`); its only
runtime need is `dbus-daemon`. Check with `command -v filechooser-portal`.

- **Debian / Raspberry Pi OS**: the apt repository at
  `https://mith.ro/go-filechooser-portal-mock/` (package
  `filechooser-portal-mock`; suites `trixie`, `forky`, `sid`,
  `raspbian-trixie`, `raspbian-forky`). The repository's README has the
  three lines. There is no Ubuntu suite.
- **Anywhere, and CI**: the release binary.

  ```
  curl -fsSL -o filechooser-portal \
    https://github.com/mithro/go-filechooser-portal-mock/releases/latest/download/filechooser-portal-linux-amd64
  chmod +x filechooser-portal      # also -arm64, -armhf, -i386, -riscv64; SHA256SUMS alongside
  ```
- **With Go**: `go install github.com/mithro/go-filechooser-portal-mock/cmd/filechooser-portal@latest`
- The harness takes another location from `$FILECHOOSER_PORTAL` (and Chrome's
  from `$CHROME`).

The Python original (`mithro/filechooser-portal-mock`) has the same command
line and handshake, plus a `file_chooser_portal` pytest fixture, but needs
PyGObject and pydbus installed. Prefer the Go binary.

## When it does not load

Look at `portal.log` first; it tells you which half failed.

| What you see | Cause | Fix |
|---|---|---|
| No `OpenFile` line | Chrome never asked this portal: it is on another bus, the portal was not ready when Chrome started, the button was not clicked (developer mode off, page still loading), or Chrome is headless | Check the environment Chrome was given; start the portal first; poll for the button |
| A file chooser appears on the user's desktop | Chrome is on the user's session bus, so the real portal answered. An Xvfb display does not prevent this | Kill that Chrome (the dialog goes with it). Give it the private bus |
| `OpenFile` then `Response ... code=0`, but no extension | Chrome was given the folder and refused it: bad `manifest.json`, or the path does not exist (the portal only warns) | Pass an absolute path; read the error on `chrome://extensions` (`manifestErrors` in `getExtensionsInfo`) |
| The portal exits at once, or never prints READY | Without `--isolated-bus` it tried the real session bus, where the real portal owns the name | Always `--isolated-bus` |
| Chrome logs `Portal availability checked before test was complete` | Portal not answering when Chrome started | Wait for `FILECHOOSER_PORTAL_READY` before starting Chrome |
| Chrome says "Opening in existing browser session" and exits | That `--user-data-dir` already has a browser | A new directory per run |
| `dbus-daemon` fails to start | Socket path over 107 bytes because `XDG_RUNTIME_DIR` or `TMPDIR` is deep | Shorter directory |
| Chrome exits at start with "No usable sandbox" | A container without user namespaces | `--no-sandbox` there only (`CHROMEEXT_NO_SANDBOX=1` for the harness). Not on a desktop |

Harmless noise in Chrome's log on a private bus: `fusermount3: failed to access
mountpoint /run/user/N/gvfs`, activation of `org.gtk.vfs.Daemon` and
`org.a11y.Bus`, `InterfaceNotFound` for portal properties, and `A connection
to the bus can't be made` at teardown.

## Limits to know

- **One answer per portal.** Every dialog that Chrome opens on that bus (an
  upload, a "Save as") gets the same path, so one harness Chrome loads one extension. For two
  at once, or a different answer for an upload dialog, use the Go API's
  per-request handler (`filechooser.ServeIsolated(handler)`).
- **No keyring on the private bus.** Hence `--password-store=basic`, and
  hence a profile made this way holds no logins worth keeping. Do not open a
  profile that was signed in under another password store: Chrome deletes the
  cookies it cannot decrypt.
- **The ID depends on the path** unless the manifest has a `key`
  ([packaging.md](packaging.md)): first 32 hex digits of the SHA-256 of the
  absolute path, with `0-f` written as `a-p`. Moving the folder makes it a
  different extension with empty storage.
- **Chrome writes into the folder** it loads: `_metadata/` appears for
  extensions with declarativeNetRequest rules. Ignore it in git and leave
  `_*` out of builds.
- **Wayland is untested.** Every working run forced `--ozone-platform=x11`.
