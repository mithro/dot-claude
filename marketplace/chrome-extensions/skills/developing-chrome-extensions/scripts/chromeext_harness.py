#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["websockets>=13"]
# ///
"""Load an unpacked extension into real Google Chrome, invisibly.

Starts, in this order, and tears down in reverse:

  1. Xvfb on a free display            -> no window can reach the user's screen
  2. filechooser-portal --isolated-bus -> answers "Load unpacked" with EXT_DIR
  3. google-chrome with a throwaway --user-data-dir, on that display and bus
  4. a click on chrome://extensions "Load unpacked", over CDP

Nothing here touches the user's Chrome, profile, keyring, display or session
bus, and nothing needs a login, so the same code runs on CI.

Library use (pytest):

    from chromeext_harness import launch

    @pytest.fixture(scope="session")
    def chrome(tmp_path_factory):
        with launch("extension", workdir=tmp_path_factory.mktemp("chrome")) as c:
            yield c            # c.extension_id, c.cdp_http, c.cdp_ws, c.profile

Command line:

    chromeext_harness.py run EXT_DIR       # prints one JSON line, serves until SIGTERM
    chromeext_harness.py check EXT_DIR     # load, print the JSON line, exit 0/1
    chromeext_harness.py reload PORT ID    # after editing the extension
    chromeext_harness.py open PORT URL     # a new tab, e.g. chrome-extension://ID/options.html
    chromeext_harness.py eval PORT EXPR [--url-match REGEX]
    chromeext_harness.py flags EXT_DIR     # show that --load-extension is ignored
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import dataclasses
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

from websockets.sync.client import connect

CHROME_FLAGS = [
    "--ozone-platform=x11",        # the Xvfb display; never Wayland
    "--password-store=basic",      # no keyring: there is none on the private bus
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-sync",
    "--remote-debugging-port=0",   # Chrome picks; read it from DevToolsActivePort
    "--window-size=1280,900",
]

CLICK_LOAD_UNPACKED = """
(() => {
  const toolbar = document.querySelector('extensions-manager')
      .shadowRoot.querySelector('extensions-toolbar');
  const dev = toolbar.shadowRoot.querySelector('#devMode');
  if (dev && !dev.checked) { dev.click(); return 'devmode'; }
  const button = toolbar.shadowRoot.querySelector('#loadUnpacked');
  if (!button) return 'no-button';
  button.click();
  return 'clicked';
})()
"""

LIST_EXTENSIONS = """
chrome.developerPrivate.getExtensionsInfo({includeDisabled: true}).then(
  infos => infos.map(i => ({id: i.id, name: i.name, path: i.path || '',
                            location: i.location, state: i.state,
                            errors: (i.manifestErrors || []).length + (i.runtimeErrors || []).length})))
"""


class HarnessError(RuntimeError):
    pass


def die_with_parent() -> None:
    """Runs in each child before exec: SIGTERM it if the harness dies, however it dies.

    Without this a killed test run leaves an Xvfb, a bus and a Chrome behind.
    """
    ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


@dataclasses.dataclass
class Chrome:
    extension_id: str | None
    extensions: list[dict]
    port: int
    cdp_http: str          # http://127.0.0.1:PORT  (for /json, Playwright connect_over_cdp)
    cdp_ws: str            # browser-level websocket
    profile: pathlib.Path
    display: str
    bus_address: str
    pid: int               # Chrome's
    harness_pid: int       # SIGTERM this one to stop everything

    def as_json(self) -> str:
        d = dataclasses.asdict(self)
        d["profile"] = str(self.profile)
        return json.dumps(d)


def find_binary(name: str, env_var: str) -> str:
    path = os.environ.get(env_var) or shutil.which(name)
    if not path:
        raise HarnessError(f"{name} not found on PATH (set {env_var})")
    return path


def clean_env(display: str, bus_address: str) -> dict[str, str]:
    """The environment for Chrome: nothing that leads back to the user's session."""
    env = dict(os.environ)
    for name in ("WAYLAND_DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE", "DESKTOP_STARTUP_ID",
                 "XDG_ACTIVATION_TOKEN", "GNOME_KEYRING_CONTROL", "SSH_AUTH_SOCK"):
        env.pop(name, None)
    env["DISPLAY"] = display
    env["DBUS_SESSION_BUS_ADDRESS"] = bus_address
    return env


def start_xvfb(stack: contextlib.ExitStack, log) -> str:
    read_fd, write_fd = os.pipe()
    proc = subprocess.Popen(
        [find_binary("Xvfb", "XVFB"), "-displayfd", str(write_fd),
         "-screen", "0", "1280x900x24", "-nolisten", "tcp"],
        pass_fds=[write_fd], stdout=log, stderr=log, preexec_fn=die_with_parent)
    stack.callback(stop, proc)
    os.close(write_fd)
    with os.fdopen(read_fd) as fh:
        number = fh.readline().strip()
    if not number:
        raise HarnessError("Xvfb did not start; see the log")
    return f":{number}"


def start_portal(stack: contextlib.ExitStack, extension: pathlib.Path, log_path: pathlib.Path, log) -> str:
    proc = subprocess.Popen(
        [find_binary("filechooser-portal", "FILECHOOSER_PORTAL"), "--isolated-bus",
         "-v", "--log", str(log_path), str(extension)],
        stdout=subprocess.PIPE, stderr=log, text=True, preexec_fn=die_with_parent)
    stack.callback(stop, proc)
    first = proc.stdout.readline().strip()
    ready = proc.stdout.readline().strip()
    if not first.startswith("DBUS_SESSION_BUS_ADDRESS=") or ready != "FILECHOOSER_PORTAL_READY":
        raise HarnessError(f"filechooser-portal handshake failed: {first!r} {ready!r}")
    return first.split("=", 1)[1]


def stop(proc: subprocess.Popen, timeout: float = 10) -> None:
    """Stop exactly this process. Never pkill by name: that hits the user's Chrome."""
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def wait_for_port(profile: pathlib.Path, proc: subprocess.Popen, timeout: float) -> tuple[int, str]:
    marker = profile / "DevToolsActivePort"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise HarnessError(f"Chrome exited with status {proc.returncode}; see chrome.log")
        if marker.exists():
            lines = marker.read_text().split("\n")
            if len(lines) >= 2 and lines[0].isdigit():
                return int(lines[0]), lines[1]
        time.sleep(0.1)
    raise HarnessError("Chrome did not write DevToolsActivePort")


class Page:
    """A minimal CDP client for one target. Enough to evaluate JavaScript."""

    def __init__(self, ws_url: str):
        self._connection = connect(ws_url, max_size=None)
        self.ws = self._connection.__enter__()
        self.next_id = 0

    def call(self, method: str, **params):
        self.next_id += 1
        self.ws.send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        while True:
            reply = json.loads(self.ws.recv(timeout=30))
            if reply.get("id") == self.next_id:
                if "error" in reply:
                    raise HarnessError(f"{method}: {reply['error']}")
                return reply["result"]

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", expression=expression,
                           awaitPromise=True, returnByValue=True, userGesture=True)
        if "exceptionDetails" in result:
            raise HarnessError(f"JavaScript failed: {result['exceptionDetails']}")
        return result["result"].get("value")

    def close(self):
        self._connection.__exit__(None, None, None)


def extensions_page(port: int, timeout: float = 20) -> Page:
    """Open chrome://extensions in the first tab.

    Chrome ignores chrome:// URLs given on its command line, so navigate over CDP.
    """
    deadline = time.monotonic() + timeout
    targets = []
    while time.monotonic() < deadline:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json") as fh:
            targets = [t for t in json.load(fh) if t.get("type") == "page"]
        if targets:
            page = Page(targets[0]["webSocketDebuggerUrl"])
            page.call("Page.navigate", url="chrome://extensions/")
            return page
        time.sleep(0.2)
    raise HarnessError("Chrome opened no tab")


def unpacked(page: Page, extension: pathlib.Path) -> list[dict]:
    # Component and policy extensions are listed too; ours is the one at our path.
    return [e for e in page.evaluate(LIST_EXTENSIONS)
            if e["path"] and pathlib.Path(e["path"]).resolve() == extension]


def load_unpacked(page: Page, extension: pathlib.Path, timeout: float = 20) -> dict:
    deadline = time.monotonic() + timeout
    clicked = False
    while time.monotonic() < deadline:
        found = unpacked(page, extension)
        if found:
            return found[0]
        if not clicked:
            try:
                clicked = page.evaluate(CLICK_LOAD_UNPACKED) == "clicked"
            except HarnessError:
                pass  # the page is still building its shadow DOM
        time.sleep(0.3)
    raise HarnessError(
        "the extension did not load. Check manifest.json, then portal.log: no OpenFile line "
        "means Chrome never asked the portal (wrong bus, or the button was not clicked); "
        "an OpenFile line with code=0 means Chrome rejected the directory.")


@contextlib.contextmanager
def launch(extension, workdir=None, *, load="portal", extra_flags=(), no_sandbox=None,
           timeout=30.0):
    """Start invisible Chrome with EXTENSION loaded; yield a Chrome record.

    load="portal" is the method that works. load="flag" passes --load-extension
    instead, to show that branded Chrome ignores it. load="none" loads nothing.
    """
    extension = pathlib.Path(extension).resolve()
    if not (extension / "manifest.json").is_file():
        raise HarnessError(f"{extension} has no manifest.json")
    if no_sandbox is None:
        no_sandbox = os.environ.get("CHROMEEXT_NO_SANDBOX") == "1"
    with contextlib.ExitStack() as stack:
        if workdir is None:
            workdir = stack.enter_context(tempfile.TemporaryDirectory(prefix="chromeext-"))
        workdir = pathlib.Path(workdir).resolve()
        workdir.mkdir(parents=True, exist_ok=True)
        profile = workdir / "profile"
        if profile.exists():
            shutil.rmtree(profile)
        (profile / "Default").mkdir(parents=True)
        # Developer mode is an ordinary preference; set it before Chrome starts.
        (profile / "Default" / "Preferences").write_text(
            json.dumps({"extensions": {"ui": {"developer_mode": True}}}))
        log = stack.enter_context(open(workdir / "chrome.log", "w"))

        display = start_xvfb(stack, log)
        bus = start_portal(stack, extension, workdir / "portal.log", log)

        command = [find_binary("google-chrome", "CHROME"), f"--user-data-dir={profile}", *CHROME_FLAGS]
        if no_sandbox:
            command.append("--no-sandbox")
        if load == "flag":
            command += [f"--load-extension={extension}", f"--disable-extensions-except={extension}"]
        command += [*extra_flags, "about:blank"]
        chrome = subprocess.Popen(command, env=clean_env(display, bus), stdout=log, stderr=log,
                                  preexec_fn=die_with_parent)
        stack.callback(stop, chrome)

        port, browser_path = wait_for_port(profile, chrome, timeout)
        page = extensions_page(port)
        stack.callback(page.close)
        if load == "portal":
            mine = load_unpacked(page, extension)
        else:
            time.sleep(3)  # give a command-line extension every chance to appear
            mine = next(iter(unpacked(page, extension)), None)
        yield Chrome(
            extension_id=mine["id"] if mine else None,
            extensions=page.evaluate(LIST_EXTENSIONS),
            port=port, cdp_http=f"http://127.0.0.1:{port}",
            cdp_ws=f"ws://127.0.0.1:{port}{browser_path}",
            profile=profile, display=display, bus_address=bus, pid=chrome.pid,
            harness_pid=os.getpid())


def find_page(port: int, url_match: str) -> Page:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json") as fh:
        targets = [t for t in json.load(fh) if t.get("type") == "page"]
    for target in targets:
        if re.search(url_match, target.get("url", "")):
            return Page(target["webSocketDebuggerUrl"])
    raise HarnessError(f"no tab matches {url_match!r}; tabs: {[t.get('url') for t in targets]}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("run", "load, print one JSON line, serve until SIGTERM or SIGINT"),
                       ("check", "load, print the JSON line, exit 0 or 1"),
                       ("flags", "show whether this Chrome honours --load-extension")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("extension")
        sub.add_argument("--workdir", help="profile and logs go here (default: a temporary directory)")
        sub.add_argument("--no-sandbox", action="store_true", default=None,
                         help="for containers where Chrome reports no usable sandbox")
        sub.add_argument("--chrome-flag", action="append", default=[], metavar="FLAG",
                         help="extra Chrome flag; repeat for more (write --chrome-flag=--x)")
    sub = commands.add_parser("reload", help="reload the unpacked extension after an edit")
    sub.add_argument("port", type=int, help="the port a `run` printed")
    sub.add_argument("extension_id")
    sub = commands.add_parser("open", help="open URL in a new tab (extension pages included)")
    sub.add_argument("port", type=int, help="the port a `run` printed")
    sub.add_argument("url")
    sub = commands.add_parser("eval", help="evaluate JavaScript in one tab, awaiting a promise; "
                                           "prints the value as JSON")
    sub.add_argument("port", type=int, help="the port a `run` printed")
    sub.add_argument("expression")
    sub.add_argument("--url-match", default="^chrome://extensions", metavar="REGEX")
    args = parser.parse_args()
    for number in (signal.SIGTERM, signal.SIGHUP):  # unwind, so the children are stopped in order
        signal.signal(number, lambda *_: sys.exit(0))

    try:
        if args.command == "reload":
            page = find_page(args.port, "^chrome://extensions")
            page.evaluate(f"chrome.developerPrivate.reload({json.dumps(args.extension_id)}, "
                          "{failQuietly: false})")
            print(json.dumps([e for e in page.evaluate(LIST_EXTENSIONS) if e["id"] == args.extension_id]))
        elif args.command == "open":
            request = urllib.request.Request(
                f"http://127.0.0.1:{args.port}/json/new?{args.url}", method="PUT")
            with urllib.request.urlopen(request) as fh:
                print(json.load(fh)["url"])
        elif args.command == "eval":
            print(json.dumps(find_page(args.port, args.url_match).evaluate(args.expression)))
        elif args.command == "flags":
            with launch(args.extension, args.workdir, load="flag", no_sandbox=args.no_sandbox,
                        extra_flags=args.chrome_flag) as chrome:
                version = json.load(urllib.request.urlopen(chrome.cdp_http + "/json/version"))["Browser"]
                print(f"{version}: --load-extension {'LOADED' if chrome.extension_id else 'IGNORED'}")
        else:
            with launch(args.extension, args.workdir, no_sandbox=args.no_sandbox,
                        extra_flags=args.chrome_flag) as chrome:
                print(chrome.as_json(), flush=True)
                if args.command == "run":
                    signal.pause()
    except KeyboardInterrupt:
        return 0
    except HarnessError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
