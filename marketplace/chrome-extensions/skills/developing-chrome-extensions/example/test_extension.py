# /// script
# requires-python = ">=3.11"
# dependencies = ["pytest>=8", "playwright>=1.49", "websockets>=13"]
# ///
"""End-to-end example: real Google Chrome, an unpacked extension, no window, no login.

    uv run --with pytest --with playwright --with websockets pytest example/test_extension.py

Needs google-chrome, Xvfb, dbus-daemon and filechooser-portal on PATH. Playwright
is used only as a CDP client: its own browsers are never downloaded or launched.
"""
import functools
import http.server
import pathlib
import sys
import threading

import pytest
from playwright.sync_api import sync_playwright

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
from chromeext_harness import launch  # noqa: E402

EXTENSION = HERE / "extension"


@pytest.fixture(scope="session")
def chrome(tmp_path_factory):
    """One invisible Chrome, with the extension loaded, for the whole run."""
    with launch(EXTENSION, workdir=tmp_path_factory.mktemp("chrome")) as chrome:
        yield chrome


@pytest.fixture(scope="session")
def context(chrome):
    with sync_playwright() as playwright:
        # Attach to the Chrome the harness started. Never let Playwright launch
        # one: its bundled Chromium is not the browser users run.
        browser = playwright.chromium.connect_over_cdp(chrome.cdp_http)
        yield browser.contexts[0]


@pytest.fixture(scope="session")
def site(tmp_path_factory):
    """A page for the content script to run on, served from this machine."""
    root = tmp_path_factory.mktemp("site")
    (root / "index.html").write_text("<!doctype html><title>fixture</title><h1>hi</h1>")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


def test_extension_is_loaded_without_errors(chrome):
    mine = [e for e in chrome.extensions if e["id"] == chrome.extension_id]
    assert mine and mine[0]["state"] == "ENABLED" and mine[0]["errors"] == 0


def test_content_script_runs_on_a_local_page(context, site):
    page = context.new_page()
    page.goto(site)
    page.wait_for_function("document.documentElement.dataset.exampleExt === '1'")
    page.close()


def test_content_script_runs_on_a_faked_real_site(context):
    """The content script matches a real host; the page comes from the test.

    Nothing leaves the machine and no account is needed: the request for the
    real URL is answered here, and Chrome injects by URL, not by who answered.
    """
    page = context.new_page()
    page.route("https://www.example.com/**", lambda route: route.fulfill(
        content_type="text/html", body="<!doctype html><title>fake</title><h1>saved copy</h1>"))
    page.goto("https://www.example.com/watch?v=1")
    page.wait_for_function("document.documentElement.dataset.exampleExt === '1'")
    assert page.title() == "fake"
    page.close()


def test_service_worker_ran_on_install(context, chrome):
    # Any page of the extension has the service worker's chrome.* APIs and is
    # always there to ask; an idle worker has been stopped and is not.
    page = context.new_page()
    page.goto(f"chrome-extension://{chrome.extension_id}/manifest.json")
    assert page.evaluate("chrome.storage.local.get('installed')") == {"installed": True}
    page.close()
