# Automated tests and CI

Read this before writing a test for an extension or a CI job that runs one.

## What every automated test must be

- **Invisible.** Its Chrome is on its own Xvfb and its own D-Bus. Nothing
  opens, moves or takes focus on the desktop of whoever runs the tests.
- **Anonymous.** A profile created for the run and deleted after it: no Google
  account, no sync, no saved login, no keyring.
- **Separate.** Its own Chrome process, found by the port in its own
  `DevToolsActivePort`. It never attaches to, signals or reads a Chrome it did
  not start.
- **Offline-capable and credential-free.** It passes on a CI runner with no
  secrets. A check that needs a real account is not an automated test; it is
  a manual check ([manual-testing.md](manual-testing.md)).

`launch()` in `scripts/chromeext_harness.py` gives the first three. The fourth
is how you write the tests.

## Two tiers

| Tier | Runs in | Catches | Misses |
|---|---|---|---|
| Logic | Node, no browser | Parsing, rule tables, state machines, message handling, manifest contents | Anything Chrome decides: permissions, whether a rule fires, timing, focus, service worker lifetime |
| Real Chrome | the harness | Whether it loads, whether scripts inject, what `chrome.*` really returns | Sites you cannot reproduce offline |

Past projects stopped at the first tier and reported "tests pass" for
extensions that had never run in a browser. One of them shipped a manifest
whose redirect rules loaded and never fired; only a real-browser test showed
it. Have at least one tier-2 test before calling an extension working.

### Tier 1: logic in Node

Keep decisions in functions that take data and return data, in a file the
service worker loads with `importScripts()` and Node loads with `require`:

```js
// links.js: used by the worker and by the tests
function parseDraftLink(url) { /* ... */ }
if (typeof module !== "undefined") module.exports = { parseDraftLink };
```

To test the worker file itself, run it in a `node:vm` context with a fake
`chrome`:

```js
const context = vm.createContext({ chrome: fakeChrome(), console, URL,
  importScripts: (file) => vm.runInContext(
    fs.readFileSync(path.join(__dirname, file), "utf8"), context) });
vm.runInContext(fs.readFileSync("background.js", "utf8"), context);
```

- Run `node --test test/*.test.js`. A directory argument fails on Node 22, and
  no argument also executes helper files.
- Make the fake fail the way Chrome does: an API whose permission is missing
  from `manifest.json` is `undefined`. Parse the manifest in a test and assert
  the permissions the code uses.
- A fake storage area should fire `onChanged`; much extension code depends on
  it.
- Name tests for what they prove. A fake that cannot raise a window cannot
  show that "the window is not raised".

### Tier 2: real Chrome

`example/test_extension.py` is a complete, passing example (4 tests, about 2
seconds on Chrome 158). Its fixtures:

```python
@pytest.fixture(scope="session")
def chrome(tmp_path_factory):
    with launch(EXTENSION, workdir=tmp_path_factory.mktemp("chrome")) as chrome:
        yield chrome            # .extension_id .cdp_http .cdp_ws .profile .extensions

@pytest.fixture(scope="session")
def context(chrome):
    with sync_playwright() as playwright:
        yield playwright.chromium.connect_over_cdp(chrome.cdp_http).contexts[0]
```

Playwright is only a CDP client here. Do not call `playwright install`, and do
not use `launch()` or `launch_persistent_context()` from Playwright: those
start its bundled Chromium, or start Chrome its own way.

Run it:

```
uv run --with pytest --with playwright --with websockets pytest tests/
```

- **Importing the harness.** Copy `scripts/chromeext_harness.py` beside the
  tests (`tests/chromeext_harness.py`) and commit it; pytest's default import
  mode then finds `from chromeext_harness import launch`.
- **Logs.** `workdir` keeps `chrome.log` and `portal.log`; read them when a
  test fails to start.
- **Temporary files.** pytest puts `tmp_path_factory` directories under the
  system temporary directory. To keep them in the project:
  `pytest --basetemp=tmp/pytest -p no:cacheprovider` (pytest empties that
  directory at the start of each run).
- **`chrome.extensions` is a snapshot** from the moment of loading. To assert
  that nothing went wrong *during* the tests, ask again at the end, from the
  `chrome://extensions` tab:

  ```python
  tab = next(p for p in context.pages if p.url.startswith("chrome://extensions"))
  infos = tab.evaluate("chrome.developerPrivate.getExtensionsInfo({includeDisabled: true})")
  mine = next(i for i in infos if i["id"] == chrome.extension_id)
  assert mine["manifestErrors"] == [] and mine["runtimeErrors"] == []
  ```

## Testing without the real site or an account

| Need | Do |
|---|---|
| A page for a content script | Serve files from `127.0.0.1` on a free port and list `http://127.0.0.1/*` in the test build's `matches` (a match pattern without a port matches every port) |
| A content script that matches a real site (`https://www.youtube.com/*`) | Answer the real URL from the test: `page.route("https://www.youtube.com/**", lambda r: r.fulfill(content_type="text/html", body=SAVED_HTML))`. Chrome injects by URL, so the script runs on your saved copy and nothing leaves the machine |
| Realistic markup | Save the page once, by hand, trim it, remove anything personal, commit it as a fixture. Real addresses and tokens stay out of the repository (`@example.com`) |
| `chrome.storage`, alarms, messaging in the worker | Open any extension page (`chrome-extension://ID/manifest.json` works) and call `chrome.*` from it. An idle service worker has been stopped and is not there to ask |
| `chrome.storage.sync` | Works in the harness Chrome (not signed in, `--disable-sync`); it just stays local |
| `chrome.identity`, a site's private API, anything behind a login | Fake it at the boundary (one function that returns the token or the data) and test both sides of the boundary. Leave the real round trip to a manual check |
| A redirect or block rule (declarativeNetRequest) | Assert on what reached the network, below |

Seeding state: if the worker writes defaults in `onInstalled`, a test that
writes its own values straight after loading can lose the race. Wait for the
default first, or give the extension a test hook.

### Proving a request never reached a host

Playwright reports the request *before* a declarativeNetRequest redirect, so
`page.on("request")` always shows the old host. Chrome's own redirect appears
as a `307` with no server address:

```js
page.on('response', res => {
  if (new URL(res.url()).hostname !== 'old.example') return;
  checks.push(res.serverAddr().then(addr => { if (addr) leaked.push(res.url()); }));
});
const response = await page.goto(url, { waitUntil: 'commit' });
const landed = response.url();   // not page.url(): the target may redirect again
```

### Proving a block rule is what blocked it

With no network, a fetch fails anyway. Show that it is the rule (this passed
on Chrome 158; declarativeNetRequest rules are applied before Playwright's
`route` sees a request):

- answer the blocked host from the test with `page.route`, and assert the
  handler was **never called**;
- the request fails with `net::ERR_BLOCKED_BY_CLIENT` (`page.on("requestfailed")`,
  `request.failure`);
- a control host, routed the same way, succeeds;
- strongest: turn the ruleset off from an extension page
  (`chrome.declarativeNetRequest.updateEnabledRulesets({disableRulesetIds: [...]})`),
  see the same fetch succeed, and turn it back on.

## CI

The harness needs four things on the runner: Google Chrome, `Xvfb`,
`dbus-daemon`, and the `filechooser-portal` binary. No secrets.

```yaml
jobs:
  e2e:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - name: Browser test dependencies
        run: |
          sudo apt-get update
          sudo apt-get install -y --no-install-recommends xvfb dbus-daemon
          google-chrome --version   # preinstalled on GitHub's Ubuntu images
          mkdir -p "$HOME/.local/bin"
          curl -fsSL -o "$HOME/.local/bin/filechooser-portal" \
            https://github.com/mithro/go-filechooser-portal-mock/releases/latest/download/filechooser-portal-linux-amd64
          chmod +x "$HOME/.local/bin/filechooser-portal"
          echo "$HOME/.local/bin" >> "$GITHUB_PATH"
      - run: node --test test/*.test.js
      - run: uv run --with pytest --with playwright --with websockets pytest tests/ -v
      - if: failure()
        uses: actions/upload-artifact@v4
        with:
          name: chrome-logs
          path: |
            **/chrome.log
            **/portal.log
```

**Not yet run on GitHub Actions.** What has been checked: the harness and
example pass locally with the environment stripped to `PATH` and `HOME`
(`env -i`), and the download URL answers 200. On the first run, expect to
adjust one of:

- Chrome refuses to start with "No usable sandbox": set
  `CHROMEEXT_NO_SANDBOX: "1"` on the test step. Needed in containers; whether
  GitHub's VM needs it is unknown.
- A package name (`dbus-daemon` is `dbus` on older images).

Record what the first green run needed and delete this paragraph.

Keep the browser job out of the way of the quick one: tier 1 takes seconds and
should fail first.

## When a test hangs or flakes

- **Reused profile.** A second run on a profile the first left behind hung
  for 27 minutes in one session. `launch()` deletes and recreates the profile
  each time; do the same in your own launcher.
- **Waiting on a sleep.** Poll for the state instead
  (`page.wait_for_function`, or polling `getExtensionsInfo`).
- **Same-origin iframes.** Dialogs on Google sites are often iframes;
  `page.get_by_role` on the main frame silently finds the wrong element.
  Go through `page.frames`.
- **Leftovers.** The harness's children die with it, even on `kill -9`. If
  you write your own launcher, give each child `PR_SET_PDEATHSIG` or a process
  group, and never clean up by process name.
- **A dialog the test did not expect** (upload, download, "Save as") is
  answered by the portal with the extension directory. That is probably not
  what the test wanted; avoid triggering them or use the Go handler API.
