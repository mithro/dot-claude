# Debugging an extension

Read this when an extension loads but does the wrong thing, or does nothing.

## Get evidence before a theory

In one project two confident explanations for a bug were both wrong, and the
user had to say "Make the extension do proper logging so you can debug". Do
that first.

- **Reproduce it in your own Chrome** ([manual-testing.md](manual-testing.md),
  option A), not by asking the user what they see.
- **Chrome's recorded errors**: on the `chrome://extensions` tab,
  `chrome.developerPrivate.getExtensionsInfo()` gives `manifestErrors` and
  `runtimeErrors` per extension.
- **Chrome's log**: add `--enable-logging=stderr --v=1` (harness:
  `--chrome-flag=--enable-logging=stderr`) and read `chrome.log`. This is
  where ignored flags, missing native hosts and rejected manifests are named.
- **A log the extension keeps**: the last N entries in `chrome.storage.local`,
  written by one `log()` function. Read it from an extension page. It survives
  the service worker stopping, which `console.log` in a closed worker does not.
- **What Chrome registered**: `Default/Preferences` in the profile, under
  `extensions.settings`, shows whether an extension exists at all. Read it;
  do not edit it.

## Symptom to cause

Entries marked (seen) were hit and fixed in a real session; (reasoned) were
found by review and not reproduced.

### Loading

| Symptom | Cause | Fix |
|---|---|---|
| Launched with `--load-extension`, nothing there, no error | Google Chrome ignores the flag (seen) | [loading-unpacked.md](loading-unpacked.md) |
| Storage empty and site permissions gone after moving the folder | The unpacked ID is a hash of the absolute path (seen) | A `key` in the manifest ([packaging.md](packaging.md)), or do not move it |
| Untracked `_metadata/` in the source tree | Chrome writes indexed rulesets into the folder it loads (seen) | gitignore it; exclude `_*` from builds, Chrome reserves the prefix |
| `SyntaxError: Identifier 'x' has already been declared` on an options page | Classic scripts on one page share a global scope; two files declared the same `const` (seen) | One global per file, or modules |

### Permissions and rules

| Symptom | Cause | Fix |
|---|---|---|
| A declarativeNetRequest `redirect` rule is indexed but never fires | `declarativeNetRequest` alone covers `block` and `allow`; a redirect also needs host permission for the request's URL (seen, Chromium 156) | `"host_permissions": ["*://old.example/*"]`. Permission for the page that starts the request is not needed |
| `chrome.alarms` (or another API) is `undefined` | The permission is missing from the manifest (seen) | Add it; assert it in a test |
| An old version's behaviour persists after an update | Settings an earlier version made (a `contentSettings` allowance, stored state) outlive the permission being removed (seen) | Clear them in `onInstalled`, or tell the user how |
| `chrome://` pages are unaffected | Content scripts and request rules do not apply to `chrome://` URLs (reasoned) | `tabs.onUpdated` and `tabs.update`, with the `tabs` permission |

### Service worker

| Symptom | Cause | Fix |
|---|---|---|
| Works, then stops when the browser is idle | The worker only runs on events; with none it is stopped (seen) | A `chrome.alarms` alarm for periodic work |
| A periodic alarm never fires, or fires late | The worker's top level runs on every wake; an unconditional `alarms.create()` restarts the countdown each time (seen) | Create it only if `alarms.get()` finds none (below) |
| State is lost between events | Globals die with the worker | Keep state in `chrome.storage` |
| Two writers corrupt stored data | Async handlers interleave; a batch with duplicate keys lost data (seen) | Route every write through one promise chain in the worker |
| Test values overwritten just after install | The worker's `onInstalled` seeding raced the test (seen) | Wait for seeding, then write |

```js
chrome.alarms.get(NAME, (alarm) => {
  if (!alarm) chrome.alarms.create(NAME, { periodInMinutes: 2 });
});
chrome.alarms.onAlarm.addListener((a) => { if (a.name === NAME) doWork(); });
```

### Content scripts and pages

| Symptom | Cause | Fix |
|---|---|---|
| A content script stops answering after the extension is reloaded | Tabs opened before the reload keep the old, orphaned script (seen) | Reload the tab. In the script, wrap `chrome.runtime.sendMessage` so a synchronous throw is caught: `Promise.resolve().then(() => chrome.runtime.sendMessage(m))` |
| Page-context code cannot reach the extension | Only content scripts have `chrome.runtime` | A `document_start` content script that relays `window.postMessage` to `runtime.sendMessage`. Any script on that page can use the relay, so do not expose secrets through it |
| An element is not found on a Google page | It is inside a same-origin iframe (seen) | Search every frame |
| A link form is not handled | Only one URL shape was matched; the same thing has several (`/u/0/#drafts?compose=`, `?authuser=`, `#all?compose=`) (seen) | Collect real examples, table-test the parser |
| The site ignores a link the second time | The site's own state: Gmail ignores a compose link it has already popped out (seen) | Find what the site does itself; a plain URL the site already supports beat twelve commits of workaround |

### Windows, tabs and focus

| Symptom | Cause | Fix |
|---|---|---|
| The user's windows jump or change focus | A tab opened by `window.open` raises its opener's window (reasoned from Chromium source) | Do not open or move windows to get work done. Redirect the navigation the user already made (`webNavigation.onBeforeNavigate` then `tabs.update`), which leaves no extra history entry |
| A link opens a small popup window instead of a tab | The page called `window.open(url, name, "width=...")` (seen) | Navigate the tab yourself |
| A tab the extension opened cannot be found again | `openerTabId` is not what you assumed (seen) | Match on the tab's URL |
| `tabs.discard` fails on tabs restored at startup | Never-loaded tabs report `discarded: false` and cannot be discarded (seen, Chrome 156) | Look at the tab's `status` as well |
| Windows are missing from `chrome.windows.getAll` | Incognito windows, and other profiles: each profile runs its own copy of the extension (seen) | Give each profile an ID in `storage.local`; expect incognito to be absent |

An extension that moves focus or opens windows disturbs its user every time
it runs. Treat any `windows.create`, `windows.update({focused})`,
`tabs.create({active: true})` or `tabs.move` as a design smell and look for
the version that changes where an existing navigation goes.

### Storage

| Symptom | Cause | Fix |
|---|---|---|
| `storage.sync` writes fail with real data | About 100 KB in total and 8 KB per item; one real history was 9.2 MB (seen) | `storage.local` with `unlimitedStorage`, one key per record, and sync through something else |
| Tabs do not agree on state | Each context cached its own copy | Use `chrome.storage.onChanged` as the bus between contexts |

### Native messaging

| Symptom | Cause | Fix |
|---|---|---|
| `Can't find manifest for native messaging host` | Chrome looked where the manifest is not. With `--user-data-dir`, per-user manifests are read from `<user-data-dir>/NativeMessagingHosts/` (seen in go-claude-profile; the snap Chromium case that failed was never retried there) | Copy the host manifest into the test profile |
| The host rejects the extension | `allowed_origins` has another ID | Compute the unpacked ID from the path before loading, or fix it with a `key` |
| The reply to a command describes the old state | The host answered from data written by the same call that delivered the command (seen) | Wait for the next export before reporting |
| Framing errors | The protocol is a 4-byte little-endian length, then JSON, each way | Test the host with exactly that framing in a unit test |
| Every profile overwrites one output file | The host is shared by all profiles (seen) | Include a profile ID in the message; validate it before using it in a filename |

### Sign-in and OAuth

| Symptom | Cause | Fix |
|---|---|---|
| `chrome.identity.getAuthToken` fails after the ID changes | The OAuth client is bound to the extension ID | Fix the ID with a `key` from the first day |
| The token is for the wrong account | It belongs to the Chrome profile's account, not the account signed in on the page | Design for that; say so in the UI |
| A profile you signed in comes back signed out | It was opened with a different `--password-store`; Chrome dropped cookies it could not decrypt (seen) | The same store on every launch of that profile, from the first |
| A copied or cookie-injected session is rejected by Google | Sessions are bound to the browser that made them (seen; cause inferred) | Sign in, in the Chrome that will be used |

## Your own tooling

| Symptom | Cause | Fix |
|---|---|---|
| Your shell dies with exit 144 | `pkill -f PATH` or `pgrep -f ... | xargs kill` matched your own command line (seen, more than once) | Kill by recorded PID |
| "Opening in existing browser session" | The Chrome you meant to replace was still running, or the profile is the user's | Check it exited; new `--user-data-dir` |
| A smoke test through a pipe prints nothing | Output buffering before `head` | Write to a file and poll it |
| Tests that "pass" while the feature is broken | The fake `chrome` does not model the behaviour | One real-Chrome test for it |
