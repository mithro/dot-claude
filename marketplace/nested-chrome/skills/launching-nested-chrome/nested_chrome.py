#!/usr/bin/env python3
"""Run a private Chrome inside a nested Xephyr display for an agent to drive.

The browser uses a copy of the Chrome profile signed in as (or else named
after) the Claude account Claude Code is logged into, never the user's real
profile. The copy loses its Chrome sign-in and sync identity before Chrome
first opens it, and sync is off. Website logins stay. It runs
on its own X display, so no window appears on the desktop, and a clipboard
bridge lets the user copy on the desktop and paste in the nested browser
(and back).

    nested_chrome.py profiles               list profiles, mark the match
    nested_chrome.py start                  print the deviceId of a working nested Chrome,
                                            starting one if there is none
    nested_chrome.py start --purpose NAME   the single-purpose profile NAME
    nested_chrome.py adopt DIR --purpose NAME [--device ID]
    nested_chrome.py setup [INSTANCE]       show the user its login pages again
    nested_chrome.py status                 show what is running
    nested_chrome.py stop [INSTANCE]        stop that Chrome, leave the nested display open
    nested_chrome.py stop-display           close the nested display
    nested_chrome.py clipbridge HOST NESTED internal: the clipboard bridge

Linux/X11 only (works on a Wayland desktop through XWayland). Needs Xephyr,
xclip, xdotool and google-chrome.
"""

import argparse
import contextlib
import ctypes
import fcntl
import json
import os
import re
import select
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python -I leaves it out
from grants import grant_file, grant_session, load_grant, revoke_chrome, save_grant  # noqa: E402

CHROME_DIR = os.path.expanduser("~/.config/google-chrome")
CLAUDE_EXT = "fcoeoabgfenejglbffodgkkbkcdhcgfn"  # Claude in Chrome
NATIVE_HOST = "com.anthropic.claude_code_browser_extension.json"
# Extensions a copy keeps; all others go, with their stored data.
KEEP_EXTENSIONS = {
    CLAUDE_EXT,
    "dhdgffkkebhmkfjojejmpbldmpobfkfo",  # Tampermonkey
    "ddkjiahejlhfcafbddmgiahcphecmpfh",  # uBlock Origin Lite
}
COMPONENT_LOCATIONS = {5, 10}  # parts of Chrome itself, e.g. the PDF viewer
DISABLED_BY_USER = 1  # Chrome's disable reason for the switch in chrome://extensions
# What registers an installed extension; the rest is runtime state.
EXT_REGISTRATION = {"active_permissions", "creation_flags", "cws-info", "first_install_time", "from_webstore",
                    "granted_permissions", "last_update_time", "location", "manifest", "path",
                    "was_installed_by_default", "was_installed_by_oem", "withholding_permissions",
                    "disable_reasons"}
IDENTIFY_WAIT, IDENTIFY_POLL = 60, 1  # seconds for an extension to go or return
HUNG_AFTER = 30  # seconds without an answer on its own socket
SOURCE_FILE = "nested-chrome-source.json"
CONFIG_DIR = os.path.expanduser("~/.config")
STATE_FILE = "nested-chrome.json"
# Text that must be in the command line of each process the state file names.
PROCESS_MARK = {"xephyr": "Xephyr", "clipbridge": "clipbridge", "chrome": "chrome"}

# Profile parts never copied: caches (large, rebuilt), the open tabs of the
# real browser, Chrome sign-in, sync and push-messaging identities (a clone
# would share the real profile's sync device and GCM registrations) and
# installed web apps (Chrome would write .desktop launchers for them into
# the user's desktop).
COPY_EXCLUDE = {
    "Cache", "Code Cache", "GPUCache", "DawnGraphiteCache", "DawnWebGPUCache",
    "Sessions", "Sessions_Encrypted", "Web Applications",
    "Sync Data", "Sync App Settings", "Sync Extension Settings", "GCM Store",
    "Accounts", "Google Profile Picture.png", "Collaboration", "DataSharing",
    "EncryptedBookmarks2", "EncryptedBookmarks2.bak",
    "Account Web Data", "Account Web Data-journal",
    "Login Data For Account", "Login Data For Account-journal",
    "trusted_vault.pb", "passkey_enclave_state",
    "LOCK", "SingletonLock", "SingletonSocket", "SingletonCookie",
}
# Temp files of interrupted writes: old copies of Preferences and others.
COPY_EXCLUDE_PREFIX = ("Singleton", ".com.google.Chrome.")
# What identifies the Google account in the files that are copied.
IDENTITY_PREFS = {"account_info", "account_tracker_service_last_update", "account_values",
                  "gaia_cookie", "gcm", "google", "invalidation", "invalidations", "signin", "sync"}
IDENTITY_TABLES = {
    "Web Data": {"token_service", "autofill_sync_metadata", "autofill_model_type_state"},
    "Login Data": {"sync_entities_metadata", "sync_model_metadata"},
}


def claude_account():
    out = subprocess.run(["claude", "auth", "status"], capture_output=True,
                         text=True, check=True).stdout
    return json.loads(out)["email"]


def read_prefs(path):
    try:
        with open(os.path.join(path, "Preferences")) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def primary_account(prefs):
    """Email of the Google account a profile is signed in to Chrome with.

    account_info also lists accounts only signed in on the web; the primary
    one is the one google.services.account_id names.
    """
    primary = prefs.get("google", {}).get("services", {}).get("account_id")
    for a in prefs.get("account_info", []):
        if primary and primary in (a.get("account_id"), a.get("gaia")):
            return a.get("email", "")
    return ""


def claude_ext_state(path, prefs):
    if not os.path.isdir(os.path.join(path, "Extensions", CLAUDE_EXT)):
        return "no"
    ext = prefs.get("extensions", {}).get("settings", {}).get(CLAUDE_EXT, {})
    return "disabled" if ext.get("disable_reasons") else "yes"


def chrome_profiles():
    state = json.load(open(os.path.join(CHROME_DIR, "Local State")))
    for pdir, info in state["profile"]["info_cache"].items():
        path = os.path.join(CHROME_DIR, pdir)
        prefs = read_prefs(path)
        yield {
            "dir": pdir,
            "name": info.get("name", ""),
            # Non-empty only when the profile is signed in to Chrome itself
            # (the identity Chrome sync uses), not just to websites.
            "chrome_account": info.get("user_name", "") or primary_account(prefs),
            "claude_ext": claude_ext_state(path, prefs),
        }


def slug(account):
    return re.sub(r"[^a-z0-9]+", "-", account.lower()).strip("-")


def nested_dir(account, cdp=False, n=1):
    """User-data-dir of the account's nth nested Chrome with this setup."""
    return os.path.join(CONFIG_DIR, f"chrome-nested-{slug(account)}" + ("-cdp" if cdp else "")
                        + (f"-{n}" if n > 1 else ""))


def instances(account, cdp):
    """The existing user-data-dirs of the account with this setup, in order."""
    found = []
    base = os.path.basename(nested_dir(account, cdp))
    for name in os.listdir(CONFIG_DIR):
        m = re.fullmatch(re.escape(base) + r"(?:-(\d+))?", name)
        if m and os.path.isdir(os.path.join(CONFIG_DIR, name)):
            found.append((int(m.group(1) or 1), os.path.join(CONFIG_DIR, name)))
    return [d for _, d in sorted(found)]


def purpose_dir(name):
    """User-data-dir of a single-purpose profile: fresh, with logins for one
    purpose only. There is one of each, as its logins exist nowhere else."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name):
        sys.exit(f"error: not a purpose name: {name!r} (use a-z, 0-9 and -)")
    return os.path.join(CONFIG_DIR, f"chrome-purpose-{name}")


def purpose_settings(args):
    """What a single-purpose profile was given besides its name."""
    out = {}
    if args.home:
        if not re.match(r"https://\S+$", args.home):
            sys.exit(f"error: --home must be an https URL, not {args.home!r}")
        out["home"] = args.home
    if args.color:
        color = args.color.removeprefix("#")
        if not re.fullmatch(r"[0-9A-Fa-f]{6}", color):
            sys.exit(f"error: --color must be RRGGBB, not {args.color!r}")
        out["color"] = color
    if args.hosts:
        hosts = args.hosts.lower().split(",")
        for h in hosts:
            if not re.fullmatch(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", h):
                sys.exit(f"error: --hosts takes names such as discord.com,discord.gg (subdomains included), not {h!r}")
        home = re.match(r"https://([^/:?#]+)", args.home or "")
        if home and not any(("." + home[1].lower()).endswith("." + h) for h in hosts + BASE_HOSTS):
            sys.exit("error: --home is not on one of --hosts")
        out["hosts"] = hosts
    return out


# Allowed in every limited profile: the Claude extension, its login, updates.
BASE_HOSTS = ["claude.ai", "claude.com", "anthropic.com", "claudeusercontent.com", "challenges.cloudflare.com",
              "clients2.google.com", "clients2.googleusercontent.com", "update.googleapis.com", "gvt1.com"]


def host_limit(dest):
    """Only these hosts are reached directly; the rest goes to a proxy that
    does not exist. Port 9 is privileged, so no program of the user's can
    listen there. Covers IP addresses, and loopback too."""
    hosts = meta(dest).get("hosts")
    if not hosts:
        return []
    allowed = ["<-loopback>", *(x for h in hosts + BASE_HOSTS for x in (h, "*." + h))]
    return ["--proxy-server=socks5://127.0.0.1:9", "--proxy-bypass-list=" + ";".join(allowed)]


def home_args(dest):
    home = meta(dest).get("home")
    return [home] if home else []


def all_profiles(account):
    """Every profile this script manages: the account's general-purpose ones
    and the single-purpose ones."""
    return (instances(account, False) + instances(account, True)
            + sorted(d for d in (os.path.join(CONFIG_DIR, n) for n in os.listdir(CONFIG_DIR))
                     if os.path.basename(d).startswith("chrome-purpose-")
                     and not d.endswith(".partial") and os.path.isdir(d)))


def meta(dest):
    """What is known about the profile itself, kept while Chrome is stopped:
    the profile it was copied from and its Claude extension's deviceId."""
    try:
        with open(os.path.join(dest, SOURCE_FILE)) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def set_meta(dest, **kw):
    data = {**meta(dest), **kw}
    with open(os.path.join(dest, SOURCE_FILE), "w") as f:
        json.dump(data, f)


def cache_dir(dest):
    """Chrome keeps the disk cache of a user-data-dir under ~/.config in
    ~/.cache/<same relative path> (--disk-cache-dir does not stop that)."""
    config = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    rel = os.path.relpath(dest, config)
    return None if rel.startswith("..") else os.path.join(cache, rel)


def singleton_dir(dest):
    """The /tmp/com.google.Chrome.XXXXXX dir holding this Chrome's
    SingletonSocket; Chrome leaves it behind when stopped with SIGTERM."""
    try:
        target = os.readlink(os.path.join(dest, "SingletonSocket"))
    except OSError:
        return None
    d = os.path.dirname(target)
    ok = re.fullmatch(r"com\.google\.Chrome\.[A-Za-z0-9]{6}", os.path.basename(d))
    return d if ok and os.path.dirname(d) == os.path.realpath(os.environ.get("TMPDIR") or "/tmp") else None


def matching_profiles(account, profiles):
    """Profiles signed in as the account; only if there are none, profiles
    named after it (unless signed in as somebody else)."""
    signed_in = [p for p in profiles if p["chrome_account"].lower() == account.lower()]
    return signed_in or [p for p in profiles
                         if p["name"].lower() == account.lower() and not p["chrome_account"]]


def pick_profile(account, wanted=None):
    profiles = list(chrome_profiles())
    matches = [p for p in profiles if p["dir"] == wanted] if wanted else matching_profiles(account, profiles)
    if len(matches) != 1:
        sys.exit(f"error: {len(matches)} Chrome profiles match {wanted or account!r}; "
                 "run `profiles` and pass --profile DIR, or --fresh for an empty profile")
    return matches[0]


def copy_profile(src, dest):
    def ignore(d, names):
        top = os.path.abspath(d) == os.path.abspath(src)
        return [n for n in names if (top and n in COPY_EXCLUDE) or n.startswith(COPY_EXCLUDE_PREFIX)]
    shutil.copytree(src, os.path.join(dest, "Default"), ignore=ignore, symlinks=True,
                    ignore_dangling_symlinks=True, dirs_exist_ok=False)


def scrub_identity(build):
    """Remove the Chrome sign-in and sync identity from a copied profile.

    Must finish before Chrome first opens the copy: a Chrome that finds
    sign-in tokens while sign-in is disallowed may revoke them at Google,
    which would sign out the user's real profile too. So any failure exits.
    """
    d = os.path.join(build, "Default")
    try:
        for name, drop in (("Preferences", IDENTITY_PREFS), ("Secure Preferences", IDENTITY_PREFS),
                           ("Bookmarks", {"sync_metadata"}), ("Bookmarks.bak", {"sync_metadata"})):
            path = os.path.join(d, name)
            if not os.path.exists(path):
                continue
            with open(path) as f:
                data = json.load(f)
            data = {k: v for k, v in data.items() if k not in drop}
            # Integrity hashes of the prefs just removed.
            macs = data.get("protection", {}).get("macs", {})
            for k in [k for k in macs if k in drop]:
                del macs[k]
            with open(path, "w") as f:
                json.dump(data, f)
        for name, tables in IDENTITY_TABLES.items():
            path = os.path.join(d, name)
            if not os.path.exists(path):
                continue
            db = sqlite3.connect(path, isolation_level=None)
            try:
                db.execute("pragma secure_delete=on")
                have = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
                for t in sorted(tables & have):
                    db.execute(f'delete from "{t}"')
                db.execute("vacuum")  # tokens must not survive in free pages
            finally:
                db.close()
            for tail in ("-journal", "-wal"):
                if os.path.exists(path + tail):
                    os.remove(path + tail)
    except (OSError, ValueError, sqlite3.Error) as e:
        sys.exit(f"error: could not remove the Chrome sign-in identity from the copy: {e!r}. "
                 "Nothing was launched. If Chrome is running, close it and try again.")


def harden_prefs(build, dest):
    """Prefs that keep the nested browser quiet and unlinked."""
    path = os.path.join(build, "Default", "Preferences")
    prefs = json.load(open(path)) if os.path.exists(path) else {}
    def put(dotted, value):
        node = prefs
        *parents, leaf = dotted.split(".")
        for k in parents:
            node = node.setdefault(k, {})
        node[leaf] = value
    put("signin.allowed", False)                 # no Chrome sign-in, so no sync
    put("signin.allowed_on_next_startup", False)
    put("profile.default_content_setting_values.notifications", 2)  # host desktop popups
    put("download.prompt_for_download", False)   # file dialogs can open via the host portal
    put("download.default_directory", os.path.join(dest, "Downloads"))
    put("pinned_tabs", [])                       # else it opens the user's mail and chats
    put("session.startup_urls", [])
    put("session.restore_on_startup", 5)         # start on the new tab page
    put("profile.exit_type", "Normal")           # a running Chrome's profile says "Crashed"
    put("browser.has_seen_welcome_page", True)
    m = meta(dest)
    if m.get("purpose"):
        # Chrome drops session cookies, and with them some logins, unless it is
        # to continue where it left off. No tabs return: drop_session().
        put("session.restore_on_startup", 1)
        put("credentials_enable_service", True)
        put("autofill.profile_enabled", False)
        put("autofill.credit_card_enabled", False)
        put("search.suggest_enabled", False)
        put("translate.enabled", False)
        put("profile.name", f"{m['purpose']} (Claude)")
        if m.get("color"):  # so that the window is recognisable
            put("browser.theme.user_color2", (0xFF000000 | int(m["color"], 16)) - (1 << 32))
            put("browser.theme.color_variant2", 3)
            put("browser.theme.color_scheme2", 2)
            put("browser.theme.is_grayscale2", False)
            put("extensions.theme", {"id": "user_color_theme_id", "system_theme": 0})
    os.makedirs(os.path.join(build, "Downloads"), exist_ok=True)
    json.dump(prefs, open(path, "w"))


def prune_extensions(build):
    """Remove every extension that is neither whitelisted nor part of Chrome."""
    d = os.path.join(build, "Default")
    prefs = read_prefs(d)
    settings = prefs.get("extensions", {}).get("settings", {})
    keep = {i for i, e in settings.items() if i in KEEP_EXTENSIONS or e.get("location") in COMPONENT_LOCATIONS}
    macs = prefs.get("protection", {}).get("macs", {}).get("extensions", {})
    for node in (settings, macs.get("settings"), macs.get("settings_encrypted_hash")):
        for i in [i for i in node if i not in keep] if isinstance(node, dict) else ():
            del node[i]
    for sub in ("Extensions", "Local Extension Settings", "Managed Extension Settings", "IndexedDB"):
        path = os.path.join(d, sub)
        for name in os.listdir(path) if os.path.isdir(path) else ():
            m = re.fullmatch(r"(?:chrome-extension_)?([a-z]{32})(?:_.*)?", name)
            # The Claude extension's data holds its login and its device ID,
            # which must differ between two nested Chromes.
            if m and (m.group(1) not in keep or (m.group(1) == CLAUDE_EXT and sub != "Extensions")):
                shutil.rmtree(os.path.join(path, name))
    with open(os.path.join(d, "Preferences"), "w") as f:
        json.dump(prefs, f)


def drop_session(dest):
    """Forget the tabs of the previous run, so that none reopen even if
    Chrome crashed. harden_prefs clears the crash flag and pinned tabs."""
    for s in ("Sessions", "Sessions_Encrypted"):
        shutil.rmtree(os.path.join(dest, "Default", s), ignore_errors=True)


def ext_donor():
    """(extension dir, its registration) of the Claude extension in a local profile."""
    if not os.path.exists(os.path.join(CHROME_DIR, "Local State")):
        return None
    for p in chrome_profiles():
        path = os.path.join(CHROME_DIR, p["dir"])
        entry = read_prefs(path).get("extensions", {}).get("settings", {}).get(CLAUDE_EXT, {})
        rel = entry.get("path", "")
        src = os.path.join(path, "Extensions", rel)
        if (re.fullmatch(CLAUDE_EXT + r"/[0-9._]+", rel) and os.path.exists(os.path.join(src, "manifest.json"))
                and not set(entry.get("disable_reasons", [])) - {DISABLED_BY_USER}):
            return src, entry
    return None


def ensure_claude_ext(build):
    """Install (from another local profile) and enable the Claude extension in
    the nested profile. Takes the code and registration only: the extension's
    stored data, which holds its Claude login, is never taken from a donor."""
    d = os.path.join(build, "Default")
    prefs = read_prefs(d)
    settings = prefs.setdefault("extensions", {}).setdefault("settings", {})
    if not (settings.get(CLAUDE_EXT) and os.path.isdir(os.path.join(d, "Extensions", CLAUDE_EXT))):
        donor = ext_donor()
        if not donor:
            print("warning: no local profile to install the Claude in Chrome extension from; "
                  "install it from the Web Store in the nested window", file=sys.stderr)
            return
        src, entry = donor
        shutil.copytree(src, os.path.join(d, "Extensions", entry["path"]), dirs_exist_ok=True)
        settings[CLAUDE_EXT] = {k: v for k, v in entry.items() if k in EXT_REGISTRATION}
    entry = settings[CLAUDE_EXT]
    entry["disable_reasons"] = [r for r in entry.get("disable_reasons", []) if r != DISABLED_BY_USER]
    if entry["disable_reasons"]:
        print(f"warning: Chrome itself disabled the Claude extension (reasons {entry['disable_reasons']}); "
              "left as is, see chrome://extensions in the nested window", file=sys.stderr)
    macs = prefs.get("protection", {}).get("macs", {}).get("extensions", {})
    for k in ("settings", "settings_encrypted_hash"):
        if isinstance(macs.get(k), dict):
            macs[k].pop(CLAUDE_EXT, None)  # hash of the entry before the change
    with open(os.path.join(d, "Preferences"), "w") as f:
        json.dump(prefs, f)


def install_native_host(dest):
    """Chrome reads native-messaging manifests from <user-data-dir>/NativeMessagingHosts,
    so the Claude extension in the copy needs its own copy to reach Claude Code."""
    src = os.path.join(CHROME_DIR, "NativeMessagingHosts", NATIVE_HOST)
    if os.path.exists(src):
        os.makedirs(os.path.join(dest, "NativeMessagingHosts"), exist_ok=True)
        shutil.copy2(src, os.path.join(dest, "NativeMessagingHosts", NATIVE_HOST))


def free_display(start=40):
    n = start
    while os.path.exists(f"/tmp/.X11-unix/X{n}") or os.path.exists(f"/tmp/.X{n}-lock"):
        n += 1
    return n


def scoped(cmd):
    """Run in a systemd scope of its own, so that it outlives the terminal
    (systemd-run execs cmd, so the pid is cmd's)."""
    if not run_systemd("systemctl", "--user", "show-environment"):
        return cmd
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", *cmd]


def spawn(cmd, env=None, log=None):
    cmd = scoped(cmd)
    out = open(log, "ab") if log else subprocess.DEVNULL
    return subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                            stderr=subprocess.STDOUT, start_new_session=True).pid


def boot_id():
    return open("/proc/sys/kernel/random/boot_id").read().strip()


def proc_start(pid):
    """Start time (clock ticks since boot) of a live process, else None."""
    try:
        stat = open(f"/proc/{pid}/stat").read()
    except OSError:
        return None
    # The command name (field 2) may contain spaces and brackets.
    fields = stat.rsplit(")", 1)[1].split()
    return None if fields[0] == "Z" else int(fields[19])


def proc_cmdline(pid):
    try:
        return open(f"/proc/{pid}/cmdline", "rb").read().decode(errors="replace")
    except OSError:
        return ""


def alive(state, key):
    """Is the process `start` recorded under `key` still running?

    A pid alone is not enough: the state file outlives a reboot or crash,
    and the pid may since have gone to an unrelated process that `stop`
    would then kill. So the process must also look like ours (command
    line) and have started when ours did (same boot, same start time).
    Reads /proc rather than kill(pid, 0), which raises PermissionError for
    another user's process."""
    pid = state.get(key)
    start = proc_start(pid)
    if start is None or PROCESS_MARK[key] not in proc_cmdline(pid):
        return False
    if "starts" not in state:  # written by a version that recorded pids only
        return True
    return state.get("boot_id") == boot_id() and state["starts"].get(key) == start


def load_state(dest):
    try:
        return json.load(open(os.path.join(dest, STATE_FILE)))
    except FileNotFoundError:
        return None


def save_state(dest, state):
    with open(os.path.join(dest, STATE_FILE), "w") as f:
        json.dump(state, f)


BROWSER_KEYS = ("chrome",)
SERVER_KEYS = ("clipbridge", "xephyr")


class ClientMessage(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int), ("data", ctypes.c_long * 5), ("pad", ctypes.c_long * 24)]


def close_windows(display, pid, timeout=10):
    """Close this Chrome as the X button of its window does, so that pages run
    their unload handlers: SIGTERM skips them, and sites that save their login
    there (Discord) come back logged out."""
    ids = chrome_windows(display, pid)
    if not ids:
        return
    x = ctypes.CDLL("libX11.so.6")
    x.XOpenDisplay.restype, x.XInternAtom.restype = ctypes.c_void_p, ctypes.c_ulong
    d = x.XOpenDisplay(f":{display}".encode())
    if not d:
        return
    d = ctypes.c_void_p(d)
    for w in ids:
        m = ClientMessage(type=33, window=w, message_type=x.XInternAtom(d, b"WM_PROTOCOLS", 0), format=32)
        m.data[0] = x.XInternAtom(d, b"WM_DELETE_WINDOW", 0)
        x.XSendEvent(d, ctypes.c_ulong(w), 0, ctypes.c_long(0), ctypes.byref(m))
    x.XCloseDisplay(d)
    end = time.time() + timeout
    while proc_start(pid) and chrome_windows(display, pid) and time.time() < end:
        time.sleep(0.2)
    time.sleep(1)  # it writes what the pages saved


def close_chrome(dest, state):
    if alive(state, "chrome") and not proc_stopped(state["chrome"]):
        close_windows(state["display"], state["chrome"])
    stop_recorded(dest, state, BROWSER_KEYS)


def stop_recorded(dest, state, keys):
    """Stop what the state file recorded and remove it, whatever happens."""
    sdir = singleton_dir(dest)  # read before Chrome exits
    try:
        for k in keys:
            if not alive(state, k):
                continue
            try:
                os.killpg(state[k], signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                continue
            for _ in range(50):
                if not alive(state, k):
                    break
                time.sleep(0.1)
            else:
                print(f"warning: {k} (pid {state[k]}) did not exit after SIGTERM", file=sys.stderr)
    finally:
        if sdir and not alive(state, "chrome"):
            shutil.rmtree(sdir, ignore_errors=True)
        try:
            os.remove(os.path.join(dest, STATE_FILE))
        except FileNotFoundError:
            pass


def devtools_active_port(dest):
    """(port, websocket path) Chrome wrote once its CDP server was listening."""
    try:
        port, ws_path = open(os.path.join(dest, "DevToolsActivePort")).read().split()[:2]
        return int(port), ws_path
    except (OSError, ValueError):
        return None


def cdp_up(port, ws_path):
    """Version info from the CDP server on `port`, only if it is our Chrome.

    Anything can answer on a local port - another browser that had it first,
    say - and evaluating JavaScript there would run in the wrong browser with
    its cookies. Our Chrome is the one whose browser websocket path matches
    the DevToolsActivePort file in our own user-data-dir."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
            version = json.load(r)
    except (OSError, ValueError):
        return None
    if not ws_path or not version.get("webSocketDebuggerUrl", "").endswith(ws_path):
        return None
    return version


def cmd_profiles(args):
    account = args.account or claude_account()
    print(f"Claude Code account: {account}\n")
    profiles = list(chrome_profiles())
    matches = [p["dir"] for p in matching_profiles(account, profiles)]
    for p in profiles:
        print(f"{'*' if p['dir'] in matches else ' '} {p['dir']:<12} name={p['name']!r:<24} "
              f"account={p['chrome_account'] or '-':<28} claude-ext={p['claude_ext']}")
    print("\naccount = the Google account the profile is signed in to Chrome with."
          "\n* = signed in as the Claude account or, if no profile is, named after it;"
          "\n    `start` copies it without its Chrome sign-in and sync identity."
          "\nNo *? Pass --profile DIR, or use --fresh.")


class McpError(Exception):
    pass


class NotConnected(Exception):
    pass


class Browsers:
    """Claude Code's own browser MCP server. It holds the login; this script
    never sees a token."""

    def __init__(self):
        self.n, self.buf = 0, b""
        try:
            self.proc = subprocess.Popen(["claude", "--claude-in-chrome-mcp"], bufsize=0,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        except OSError as e:
            raise McpError(f"cannot run claude: {e}")
        try:
            self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "nested-chrome", "version": "1"}})
            self.send({"method": "notifications/initialized"})
        except BaseException:
            self.close()
            raise

    def close(self):
        self.proc.terminate()
        self.proc.wait()
        self.proc.stdin.close()
        self.proc.stdout.close()

    def send(self, msg):
        try:
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}).encode() + b"\n")
        except OSError as e:
            raise McpError(f"browser MCP server: {e}")

    def rpc(self, method, params, timeout=30):
        self.n += 1
        self.send({"id": self.n, "method": method, "params": params})
        end = time.time() + timeout
        while True:
            line, sep, rest = self.buf.partition(b"\n")
            if sep:
                self.buf = rest
                msg = json.loads(line)
                if msg.get("id") != self.n or "method" in msg:
                    continue
                if "error" in msg:
                    raise McpError(str(msg["error"]))
                return msg["result"]
            left = end - time.time()
            if left <= 0 or not select.select([self.proc.stdout], [], [], left)[0]:
                raise McpError(f"no answer from the browser MCP server to {method}")
            data = os.read(self.proc.stdout.fileno(), 65536)
            if not data:
                raise McpError("the browser MCP server exited")
            self.buf += data

    def call(self, name, **args):
        res = self.rpc("tools/call", {"name": name, "arguments": args})
        text = next((c["text"] for c in res.get("content", []) if c["type"] == "text"), "")
        if res.get("isError"):
            raise McpError(text[:300])
        return text


def list_devices(browsers):
    try:
        return json.loads(browsers.call("list_connected_browsers"))
    except ValueError:  # a sentence when none is connected
        return []


def session_has_tab(dest, tab):
    """Whether this Chrome recorded the tab (its ID, as int32) in its session
    files, which it writes every few seconds. start empties them first."""
    for s in ("Sessions", "Sessions_Encrypted"):
        d = os.path.join(dest, "Default", s)
        for name in os.listdir(d) if os.path.isdir(d) else ():
            with contextlib.suppress(FileNotFoundError), open(os.path.join(d, name), "rb") as f:
                if struct.pack("<i", tab) in f.read():
                    return True
    return False


def tab_ids(browsers, tool, **args):
    return set(map(int, re.findall(r'"?tabId"?:? *(\d+)', browsers.call(tool, **args))))


def probe_device(browsers, device, dest, tab_timeout):
    """Raise NotConnected unless the extension drives the Chrome of `dest`:
    the blank tab it opens must show up in that Chrome's session files. No
    page is loaded, as that would ask the user for permission."""
    browsers.call("select_browser", deviceId=device)
    before = tab_ids(browsers, "tabs_context_mcp", createIfEmpty=False)
    browsers.call("tabs_context_mcp", createIfEmpty=True)
    mine = tab_ids(browsers, "tabs_context_mcp", createIfEmpty=False) - before
    if not mine:  # a group was open already
        browsers.call("tabs_create_mcp")
        mine = tab_ids(browsers, "tabs_context_mcp", createIfEmpty=False) - before
    if not mine:
        raise NotConnected("could not open a tab")
    tab = max(mine)
    try:
        end = time.time() + tab_timeout
        while not session_has_tab(dest, tab):
            if time.time() >= end:
                raise NotConnected("the tab it opened is not in this Chrome")
            time.sleep(0.2)
    finally:
        browsers.call("tabs_close_mcp", tabId=tab)


def find_device(browsers, device, dest, timeout=90, poll=2, tab_timeout=20):
    """deviceId of the Claude extension in the Chrome of `dest`, proven to work.

    Leaves Claude Code's saved default on it, or as it was if it does not work.
    Opens a tab only in the device whose ID is known to be this profile's.
    """
    in_use = None
    tried, end = {}, time.time() + timeout
    while True:
        devices = list_devices(browsers)
        if not tried:
            in_use = next((d["deviceId"] for d in devices if d.get("inUse")), None)
        new = [d for d in devices if d["deviceId"] == device]
        for d in sorted(new, key=lambda d: -d["connectedAt"]):
            key = (d["deviceId"], d["connectedAt"])
            if key in tried:
                continue
            try:
                probe_device(browsers, d["deviceId"], dest, tab_timeout)
                return d["deviceId"]
            except (NotConnected, McpError) as e:
                tried[key] = f"device {d['deviceId']}: {e}"
                # Where Claude Code moves a session whose browser disconnects.
                if in_use and in_use != d["deviceId"]:
                    with contextlib.suppress(McpError):
                        browsers.call("select_browser", deviceId=in_use)
        if time.time() >= end:
            break
        time.sleep(poll)
    raise NotConnected("; ".join(tried.values()) or "the extension did not connect to Claude Code")


def identify(dest, state, account, args, skip, timeout):
    """(state, deviceId) of a Chrome whose ID is not known yet, so one no
    session can be using. Its ID is the one that goes when it is stopped and
    returns when it is started: nothing is opened in any other browser."""
    browsers = Browsers()
    ids = lambda: {d["deviceId"] for d in list_devices(browsers)}
    def wait(seconds, found):
        end = time.time() + seconds
        while not (r := found(ids())) and time.time() < end:
            time.sleep(IDENTIFY_POLL)
        return r
    try:
        known = {i for i, _ in state.get("devices_before", [])} | set(skip)
        new = wait(timeout, lambda now: now - known)
        if not new:
            raise NotConnected("the extension did not connect to Claude Code")
        print(f"{os.path.basename(dest)}: new extension connected; restarting this Chrome once to learn which ID is its own")
        try:
            close_chrome(dest, state)
            gone = wait(IDENTIFY_WAIT, lambda now: new - now)
        finally:
            state = launch(dest, account, args)
        if len(gone) != 1:
            raise NotConnected(f"cannot tell its ID: {len(gone)} disconnected with it")
        back = wait(IDENTIFY_WAIT, lambda now: gone & now)
        if not back:
            raise NotConnected("its extension did not reconnect")
        return state, back.pop()
    finally:
        browsers.close()


def check(dest, state, account, args, timeout, others):
    """(state, deviceId) of this running Chrome, proven to work."""
    device = meta(dest).get("device")
    if not device:
        args.refresh = False  # never copy again when restarting
        state, device = identify(dest, state, account, args, others, timeout)
        set_meta(dest, device=device)
        try:
            return state, validate(dest, max(timeout, 20))
        except NotConnected:
            set_meta(dest, device=None)
            raise
    return state, validate(dest, timeout)


def validate(dest, timeout):
    """deviceId of this running Chrome; NotConnected if it does not work."""
    browsers = Browsers()
    try:
        return find_device(browsers, meta(dest)["device"], dest, timeout=timeout)
    finally:
        browsers.close()


def chrome_command(dest, size, port, cdp=False):
    w, h = size.split("x")
    return ["google-chrome", f"--user-data-dir={dest}", "--profile-directory=Default",
            "--ozone-platform=x11", "--disable-sync", "--allow-browser-signin=false",
            "--no-first-run", "--no-default-browser-check", "--hide-crash-restore-bubble", "--disable-default-apps",
            "--window-position=0,0", f"--window-size={w},{h}",
            *host_limit(dest),
            # Off unless asked for: the port has no password, and port 0 makes
            # Chrome tell every site that it is automated (navigator.webdriver).
            *([f"--remote-debugging-port={port or 0}", "--remote-debugging-address=127.0.0.1"]
              if cdp or port else [])]


def display_dir():
    d = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or os.path.expanduser("~/.cache"), "nested-chrome")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def x_ready(n):
    return os.path.exists(f"/tmp/.X11-unix/X{n}")


def record(dest, state, key, pid):
    """Saved after every spawn, so that what was started can always be found."""
    state[key] = pid
    state["starts"][key] = proc_start(pid)
    save_state(dest, state)


def ensure_display(size):
    """The nested X server and its clipboard bridge: started once, then shared
    by every nested Chrome and left open until `stop-display`."""
    d = display_dir()
    state = load_state(d)
    host = os.environ.get("DISPLAY", ":0")
    if not (state and alive(state, "xephyr")):
        if state:
            stop_recorded(d, state, SERVER_KEYS)
        state = {"display": free_display(), "host": host, "boot_id": boot_id(), "starts": {}}
        n = state["display"]
        # -noreset: the server must survive its last client closing.
        record(d, state, "xephyr", spawn(["Xephyr", f":{n}", "-screen", size, "-title", f"Nested Chrome :{n}",
                                          "-resizeable", "-no-host-grab", "-noreset"],
                                         log=os.path.join(d, "xephyr.log")))
        for _ in range(50):
            if x_ready(n):
                break
            time.sleep(0.2)
        else:
            stop_recorded(d, state, SERVER_KEYS)
            sys.exit(f"error: Xephyr :{n} did not start; see {d}/xephyr.log")
    if not alive(state, "clipbridge"):
        record(d, state, "clipbridge", spawn([sys.executable, os.path.abspath(__file__), "clipbridge",
                                              state.get("host", host), f":{state['display']}"],
                                             log=os.path.join(d, "clipbridge.log")))
    return state


def display_size(display, default):
    """Current size of the nested display, which the user can resize."""
    r = subprocess.run(["xdotool", "getdisplaygeometry"], env={**os.environ, "DISPLAY": f":{display}"},
                       capture_output=True, text=True)
    return "x".join(r.stdout.split()) if r.returncode == 0 else default


def window_up(display, pid):
    """Whether this Chrome has a visible window on the nested display."""
    return subprocess.run(["xdotool", "search", "--all", "--onlyvisible", "--pid", str(pid),
                           "--class", "google-chrome"],
                          env={**os.environ, "DISPLAY": f":{display}"},
                          capture_output=True).returncode == 0


def server_display():
    state = load_state(display_dir())
    return state["display"] if state and alive(state, "xephyr") else None


@contextlib.contextmanager
def start_lock():
    """One start or stop at a time, so that two Claude sessions starting
    together share one display and one Chrome."""
    with open(os.path.join(display_dir(), "lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def wrong_setup(state, dest, args):
    """Why the running Chrome cannot be reused, or None. Looks at its real
    command line, not at what was recorded."""
    if state["display"] != server_display():
        return "it is not on the nested display"
    have = set(proc_cmdline(state["chrome"]).replace("\0", " ").split())
    want = {c for c in chrome_command(dest, args.size, args.port, args.cdp)[1:]
            if not c.startswith("--window-")}
    if missing := want - have:
        return "it runs without " + ", ".join(sorted(missing))
    if extra := {c for c in have if c.startswith(("--remote-debugging", "--enable-automation"))} - want:
        return "it runs with " + ", ".join(sorted(extra))
    return None


def source_matches(dest, args):
    """Whether this profile is the copy asked for with --profile or --fresh."""
    if not (args.profile or args.fresh):
        return True
    m = meta(dest)
    return "profile" in m and m["profile"] == (None if args.fresh else args.profile)


def cmd_start(args):
    """Print the deviceId of a working nested Chrome, starting one if needed."""
    args.cdp = bool(args.cdp or args.port)
    save_grant(os.environ.get("CLAUDE_CODE_SESSION_ID"), None)
    with start_lock():
        try:
            start(args.account or claude_account(), args)
        except McpError as e:
            sys.exit(f"error: cannot check the browsers connected to Claude Code: {e}")


def report(dest, state, device):
    ensure_logout_guard(dest, state)
    state["device"], state["setup_pages"] = device, False
    save_state(dest, state)
    set_meta(dest, device=device)
    grant_session(os.environ.get("CLAUDE_CODE_SESSION_ID"), dest, device)
    print(f"{os.path.basename(dest)}: DISPLAY=:{state['display']} CDP={state['port'] or 'off'}")
    print(f"deviceId={device}")


def chrome_ask(dest, *args, timeout=10):
    """Hand a command line to the running Chrome over its own socket. False if
    it does not answer. Unlike the google-chrome launcher, this neither kills
    a hung Chrome nor starts a second one."""
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout)
        try:
            s.connect(os.readlink(os.path.join(dest, "SingletonSocket")))
            s.sendall("\0".join(["START", os.path.expanduser("~"), "google-chrome", *args]).encode())
            s.shutdown(socket.SHUT_WR)
            return s.recv(64).startswith(b"ACK")
        except OSError:
            return False


def chrome_windows(display, pid):
    out = subprocess.run(["xdotool", "search", "--all", "--onlyvisible", "--pid", str(pid), "--class", "google-chrome"],
                         env={**os.environ, "DISPLAY": f":{display}"}, capture_output=True, text=True).stdout
    return [int(w) for w in out.split()]


def raise_window(display, pid):
    """Put this Chrome's windows on top of the nested display."""
    env = {**os.environ, "DISPLAY": f":{display}"}
    ids = subprocess.run(["xdotool", "search", "--all", "--onlyvisible", "--pid", str(pid), "--class", "google-chrome"],
                         env=env, capture_output=True, text=True).stdout.split()
    for w in ids:
        subprocess.run(["xdotool", "windowraise", w, "windowfocus", w], env=env)


def proc_stopped(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] == "T"
    except OSError:
        return False


def repair(dest, state, account, args):
    """Fix what can be fixed without the user in a Chrome that stopped
    responding. Returns its state; a new one if it had to be restarted, which
    only happens to a Chrome proven hung, so one nobody can be using."""
    name = os.path.basename(dest)
    if proc_stopped(state["chrome"]):
        print(f"{name}: its process was suspended; resuming it")
        os.killpg(state["chrome"], signal.SIGCONT)
    if not chrome_ask(dest, "--no-startup-window", timeout=HUNG_AFTER):
        print(f"{name}: hung (no answer for {HUNG_AFTER} s); restarting it on the same profile")
        stop_recorded(dest, state, BROWSER_KEYS)
        if alive(state, "chrome"):
            os.killpg(state["chrome"], signal.SIGKILL)
            for _ in range(50):
                if not alive(state, "chrome"):
                    break
                time.sleep(0.1)
        return launch(dest, account, args)
    if not window_up(state["display"], state["chrome"]):
        print(f"{name}: it had no window; opening one")
        chrome_ask(dest, "--new-window")
    install_native_host(dest)
    if reasons := (read_prefs(os.path.join(dest, "Default")).get("extensions", {}).get("settings", {})
                   .get(CLAUDE_EXT, {}).get("disable_reasons")):
        print(f"{name}: the Claude extension is turned off in it (reasons {reasons})")
    return state


def start(account, args):
    """Other sessions may be using any Chrome that runs: one with the wrong
    setup is left alone, one with the right setup is fixed, not replaced."""
    settings = purpose_settings(args)
    if settings and args.purpose is None:
        sys.exit("error: --home, --color and --hosts are for single-purpose profiles (--purpose)")
    if args.purpose is not None:
        first = purpose_dir(args.purpose)
        st = load_state(first)
        if settings and st and alive(st, "chrome"):
            sys.exit(f"error: {os.path.basename(first)} is running; its settings change only while it is stopped")
        if args.refresh or args.profile or args.cdp:
            sys.exit("error: a single-purpose profile is never a copy, refreshed or debugged")
        if not os.path.isdir(first) and not args.fresh:
            sys.exit(f"error: there is no single-purpose profile {args.purpose!r}; `status` lists them. "
                     "If the user asked for a new one, add --fresh")
        args.fresh = True
        existing = [first] if os.path.isdir(first) else []
    else:
        existing = instances(account, args.cdp)
        first = nested_dir(account, args.cdp)
    states = {d: load_state(d) for d in existing}
    up = [d for d in existing if states[d] and alive(states[d], "chrome")]
    if args.refresh and first in up:
        sys.exit(f"error: {os.path.basename(first)} is running; --refresh would delete its profile")
    known = {d: meta(d).get("device") for d in all_profiles(account)}
    others = lambda dest: {v for d, v in known.items() if d != dest and v}
    waiting = None
    for d in [] if args.refresh else up:
        why = wrong_setup(states[d], d, args) if source_matches(d, args) else "it is a copy of another profile"
        if why:
            if args.purpose is not None:
                sys.exit(f"error: {os.path.basename(d)} runs with the wrong setup: {why}. Its logins exist only "
                         "there, so there is no second one; ask the user before you `stop` it.")
            print(f"leaving {os.path.basename(d)} alone: {why}")
            continue
        state = states[d]
        try:
            report(d, *check(d, state, account, args, min(args.timeout, 20), others(d)))
            return
        except NotConnected as e:
            print(f"{os.path.basename(d)}: not responding: {e}")
            state = load_state(d) or state
        was = state["chrome"]
        state = repair(d, state, account, args)
        try:
            # A restarted Chrome takes longer to connect.
            report(d, *check(d, state, account, args, args.timeout if state["chrome"] != was else min(args.timeout, 30), others(d)))
            return
        except NotConnected:
            waiting = waiting or (d, load_state(d) or state)
    if waiting:
        set_up_with_user(*waiting, pages=[OPTIONS_PAGE])
    if args.refresh:
        dest = first
        revoke_chrome(dest)
    else:
        dest = next((d for d in existing if d not in up and source_matches(d, args)), None)
    if not dest and args.purpose is not None:
        dest = first
    n = 1
    while not dest:
        if not os.path.exists(nested_dir(account, args.cdp, n)):
            dest = nested_dir(account, args.cdp, n)
        n += 1
    new = args.refresh or not os.path.isdir(dest)
    state = launch(dest, account, args)
    try:
        # A new profile cannot connect before the user logged its extension in.
        report(dest, *check(dest, state, account, args, min(args.timeout, 5) if new else args.timeout, others(dest)))
    except NotConnected as e:
        print(f"{os.path.basename(dest)}: {e}")
        state = load_state(dest) or state
        set_up_with_user(dest, state, pages=["https://claude.ai/login", OPTIONS_PAGE] if new else [OPTIONS_PAGE])


OPTIONS_PAGE = f"chrome-extension://{CLAUDE_EXT}/options.html"


def set_up_with_user(dest, state, pages, again=False):
    """Show the user what they have to do in the nested display; exit 2."""
    if again or not state.get("setup_pages"):
        for page in pages:
            chrome_ask(dest, page)
        state["setup_pages"] = True
        state["device"] = None
        save_state(dest, state)
        time.sleep(1)
    raise_window(state["display"], state["chrome"])
    print(f"NEEDS USER: {os.path.basename(dest)} on DISPLAY=:{state['display']}, in front on the nested display.\n"
          "Its Claude extension is not connected; its settings page is open. Take a screenshot and click "
          "through it yourself as the skill's NEEDS USER section says; ask the user only for what it lists as "
          "theirs. Then run `start` again.", file=sys.stderr)
    sys.exit(2)


def one_running(account, name):
    up = [d for d in all_profiles(account)
          if (st := load_state(d)) and alive(st, "chrome")]
    chosen = [d for d in up if not name or os.path.basename(d) == name]
    if len(chosen) != 1:
        sys.exit(f"error: say which; running: {', '.join(map(os.path.basename, up)) or 'none'}")
    return chosen[0]


def run_systemd(*cmd):
    """Whether this systemd command succeeded."""
    try:
        return subprocess.run(cmd, capture_output=True).returncode == 0
    except FileNotFoundError:
        return False


def unit_of(pid):
    """The systemd unit a process is in now."""
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            name = f.read().strip().rsplit("/", 1)[-1]
    except OSError:
        return None
    return name if name.endswith((".scope", ".service")) else None


def ensure_logout_guard(dest, state):
    """A user unit that does nothing until logout or shutdown, when it closes
    this Chrome properly (close_windows) before it and the desktop are killed.
    Ordered after the unit Chrome is in, as Chrome moves itself into a scope of
    its own. It runs a copy of this file, as a plugin update removes it."""
    name, pid = os.path.basename(dest), state["chrome"]
    guard = f"nested-chrome-close-{pid}"
    if run_systemd("systemctl", "--user", "-q", "is-active", guard):
        return  # restarting it would close Chrome
    copy = os.path.join(display_dir(), "guard")
    os.makedirs(copy, mode=0o700, exist_ok=True)
    here = os.path.dirname(os.path.abspath(__file__))
    for f in ("nested_chrome.py", "grants.py"):
        shutil.copy2(os.path.join(here, f), os.path.join(copy, f + ".new"))
        os.replace(os.path.join(copy, f + ".new"), os.path.join(copy, f))
    own = unit_of(pid)
    server = unit_of((load_state(display_dir()) or {}).get("xephyr"))
    after = " ".join(u for u in (own, server, "graphical-session.target") if u)
    if not own or not run_systemd(
            "systemd-run", "--user", "--quiet", "--collect", f"--unit={guard}",
            "-p", "Type=oneshot", "-p", "RemainAfterExit=yes", "-p", "TimeoutStopSec=60",
            "-p", f"After={after}", "-p", f"BindsTo={own}", "-p", "PartOf=graphical-session.target",
            "-p", f"ExecStop=/usr/bin/python3 -I {copy}/nested_chrome.py --account {state['account']} close-chrome {name} {pid}",
            "-E", f"XDG_RUNTIME_DIR={os.environ.get('XDG_RUNTIME_DIR', '')}", "/bin/true"):
        print("warning: could not install the logout guard; run `stop` before you log out, or logins that "
              "sites save when closed are lost", file=sys.stderr)


def cmd_close_chrome(args):
    """What the logout guard runs: close this Chrome, unless it is gone or is
    by now another one."""
    for dest in all_profiles(args.account or claude_account()):
        st = load_state(dest)
        if os.path.basename(dest) == args.instance and st and alive(st, "chrome") and st["chrome"] == args.pid:
            revoke_chrome(dest)
            close_chrome(dest, st)


def cmd_adopt(args):
    """Turn an existing dedicated user-data-dir into a single-purpose profile.
    It is moved, not copied: a login used by two copies breaks."""
    src, dest = os.path.abspath(args.directory), purpose_dir(args.purpose)
    settings = purpose_settings(args)
    real, own = os.path.realpath(src), os.path.realpath(CHROME_DIR)
    if os.path.commonpath([real, own]) in (real, own):
        sys.exit("error: that is the user's own Chrome")
    if os.path.islink(src) or not os.path.exists(os.path.join(src, "Default", "Preferences")):
        sys.exit(f"error: {src} is not a Chrome user-data-dir")
    if os.path.lexists(os.path.join(src, "SingletonLock")):
        sys.exit(f"error: {src} is in use; close its Chrome the way its own launcher does, then try again")
    with start_lock():
        if os.path.lexists(dest):
            sys.exit(f"error: {dest} exists already")
        os.rename(src, dest)
        set_meta(dest, profile=None, purpose=args.purpose, device=args.device, **settings)
    print(f"{src} -> {dest}; now run `start --purpose {args.purpose}`")


def cmd_x(args):
    """Run a command on the nested display with this Chrome in front, so that
    input cannot reach the user's desktop or another nested Chrome."""
    state = load_state(one_running(args.account or claude_account(), args.instance))
    raise_window(state["display"], state["chrome"])
    env = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
    sys.exit(subprocess.run(args.command, env={**env, "DISPLAY": f":{state['display']}"}).returncode)


def cmd_setup(args):
    """Show the setup pages again. --forget: the extension was reinstalled, so
    its ID changed and has to be learned again."""
    with start_lock():
        dest = one_running(args.account or claude_account(), args.instance)
        if args.forget:
            browsers = Browsers()
            try:
                if meta(dest).get("device") in {d["deviceId"] for d in list_devices(browsers)}:
                    sys.exit("error: its extension is connected, so sessions may be using it; not forgetting its ID")
            finally:
                browsers.close()
            set_meta(dest, device=None)
            revoke_chrome(dest)
        set_up_with_user(dest, load_state(dest), ["https://claude.ai/login", OPTIONS_PAGE], again=True)


def launch(dest, account, args):
    """Start Chrome on this profile, making the profile if it does not exist."""
    old = load_state(dest)
    if old:
        stop_recorded(dest, old, BROWSER_KEYS)  # it had exited; clear what it left
    if args.refresh:
        for d in (dest, cache_dir(dest)):
            if d and os.path.isdir(d):
                shutil.rmtree(d)
    if not os.path.isdir(dest):
        # Build beside the final name and rename, so a failed copy never
        # leaves a half profile that the next start would reuse.
        p = None if args.fresh else pick_profile(account, args.profile)
        tmp = dest + ".partial"
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            os.makedirs(tmp, mode=0o700)
            if args.fresh:
                os.mkdir(os.path.join(tmp, "Default"))
            else:
                if os.path.lexists(os.path.join(CHROME_DIR, "SingletonLock")):
                    print("warning: Chrome is running, so the copy may catch a database mid-write. "
                          "If logins are missing in the nested browser, close Chrome and "
                          "run `start --refresh`.", file=sys.stderr)
                print(f"copying profile {p['dir']!r} ({p['name']}) -> {dest}")
                copy_profile(os.path.join(CHROME_DIR, p["dir"]), tmp)
                scrub_identity(tmp)
                prune_extensions(tmp)
            harden_prefs(tmp, dest)
            install_native_host(tmp)
            with open(os.path.join(tmp, SOURCE_FILE), "w") as f:
                json.dump({"profile": p and p["dir"], **({"purpose": args.purpose} if args.purpose else {})}, f)
            os.rename(tmp, dest)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)  # it may still hold sign-in tokens
            raise
    if args.purpose:
        set_meta(dest, **purpose_settings(args))
    drop_session(dest)
    harden_prefs(dest, dest)
    install_native_host(dest)
    ensure_claude_ext(dest)

    display = ensure_display(args.size)["display"]
    state = {"account": account, "display": display, "port": None, "ws_path": None, "cdp": args.cdp,
             "boot_id": boot_id(), "starts": {}}

    # Without WAYLAND_DISPLAY (and with --ozone-platform=x11) Chrome cannot
    # open its window on a Wayland desktop instead of the nested display.
    env = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
    env["DISPLAY"] = f":{display}"
    # Port 0: Chrome picks a free port and writes it to DevToolsActivePort in
    # its user-data-dir. A fixed port that something else already holds does
    # not stop Chrome starting; the other listener would just answer for it.
    active_port_file = os.path.join(dest, "DevToolsActivePort")
    if os.path.exists(active_port_file):
        os.remove(active_port_file)  # left by the previous run
    browsers = Browsers()
    try:
        state["devices_before"] = [[d["deviceId"], d["connectedAt"]] for d in list_devices(browsers)]
    finally:
        browsers.close()
    record(dest, state, "chrome", spawn(chrome_command(dest, display_size(display, args.size), args.port, args.cdp) + home_args(dest),
                                        env=env, log=os.path.join(dest, "chrome.log")))
    active = None
    for _ in range(60):
        time.sleep(0.5)
        if not alive(state, "chrome"):
            stop_recorded(dest, state, BROWSER_KEYS)
            sys.exit(f"error: Chrome exited; see {dest}/chrome.log")
        if not window_up(display, state["chrome"]):
            continue
        if not state["cdp"]:
            break
        active = devtools_active_port(dest)
        if active and cdp_up(*active):
            break
    else:
        sys.exit("error: Chrome did not open its window" + (" and CDP port" if state["cdp"] else "")
                 + (f" (is port {args.port} already in use?)" if args.port else "")
                 + f"; see {dest}/chrome.log, then run `stop`")
    if active:
        state["port"], state["ws_path"] = active
        save_state(dest, state)
    ensure_logout_guard(dest, state)
    return state


def cmd_status(args):
    account = args.account or claude_account()
    server = load_state(display_dir()) or {}
    print(f"display :{server.get('display', '-')} {'running' if alive(server, 'xephyr') else 'stopped'}, "
          f"clipboard bridge {'running' if alive(server, 'clipbridge') else 'stopped'}")
    for d in all_profiles(account):
        st = load_state(d) or {}
        up = bool(st) and alive(st, "chrome")
        print(f"{os.path.basename(d)} {'running pid ' + str(st['chrome']) if up else 'stopped'} "
              f"deviceId={(up and st.get('device')) or '-'} cdp={st.get('port') or 'off'}"
              + (f" only {','.join(meta(d)['hosts'])}" if meta(d).get("hosts") else ""))


def cmd_stop(args):
    account = args.account or claude_account()
    with start_lock():
        dest = one_running(account, args.instance)
        revoke_chrome(dest)
        close_chrome(dest, load_state(dest))
    print(f"stopped {os.path.basename(dest)}; the nested display stays open")


def cmd_stop_display(args):
    d = display_dir()
    state = load_state(d)
    if not state or not alive(state, "xephyr"):
        sys.exit("no nested display is running")
    revoke_chrome()
    for dest in all_profiles(args.account or claude_account()):
        st = load_state(dest)
        if st and alive(st, "chrome") and st["display"] == state["display"]:
            close_chrome(dest, st)
    stop_recorded(d, state, SERVER_KEYS)
    print(f"closed the nested display :{state['display']}")


def clip_get(display):
    try:
        r = subprocess.run(["xclip", "-o", "-selection", "clipboard", "-t", "UTF8_STRING"],
                           env={**os.environ, "DISPLAY": display}, capture_output=True, timeout=3)
    except subprocess.TimeoutExpired:
        return None
    return r.stdout if r.returncode == 0 and r.stdout else None


def clip_put(display, data, selections):
    for sel in selections:
        try:
            subprocess.run(["xclip", "-i", "-selection", sel], input=data,
                           env={**os.environ, "DISPLAY": display}, timeout=3)
        except subprocess.TimeoutExpired:
            pass  # one missed copy must not end the bridge; the next poll retries


def cmd_clipbridge(args):
    """Copy text clipboard changes both ways, polling twice a second.

    Uses xclip on the host display too: on a GNOME Wayland desktop the
    compositor keeps the XWayland clipboard in step, whereas wl-paste there
    has to flash a window to get focus."""
    host, nested = args.host, args.nested
    sock = f"/tmp/.X11-unix/X{nested.lstrip(':')}"
    last_host = last_nested = None
    while os.path.exists(sock):
        h, n = clip_get(host), clip_get(nested)
        if h and h != last_host:
            last_host = h
            if h != n:
                clip_put(nested, h, ("clipboard", "primary"))  # Ctrl+V and middle-click
                n = h
            last_nested = n
        elif n and n != last_nested:
            last_nested = n
            if n != h:
                clip_put(host, n, ("clipboard",))
            last_host = n
        time.sleep(0.5)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--account", help="Claude account (default: from `claude auth status`)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("profiles").set_defaults(fn=cmd_profiles)
    s = sub.add_parser("start")
    s.add_argument("--profile", help="Chrome profile directory to copy, e.g. 'Profile 2'")
    s.add_argument("--fresh", action="store_true", help="empty profile with the Claude extension; sign it in in the nested window")
    s.add_argument("--refresh", action="store_true", help="delete the copy (and logins made in it) and copy again")
    s.add_argument("--purpose", metavar="NAME", help="the single-purpose profile NAME instead of a general-purpose one (with --fresh: create it)")
    s.add_argument("--home", metavar="URL", help="with --purpose: page to open whenever this profile starts (remembered)")
    s.add_argument("--hosts", metavar="A,B", help="with --purpose: reach only these hosts and what the Claude extension needs (remembered)")
    s.add_argument("--color", metavar="RRGGBB", help="with --purpose: theme colour of its window (remembered)")
    s.add_argument("--size", default="1500x950")
    s.add_argument("--cdp", action="store_true", help="remote debugging for cdp_eval.py on a free port `start` prints (no password; sites see an automated browser)")
    s.add_argument("--port", type=int, help="like --cdp, on this port")
    s.add_argument("--timeout", type=float, default=90, help="seconds to wait for the extension to connect")
    s.set_defaults(fn=cmd_start)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("stop-display", help="close the nested X server; browsers in it exit").set_defaults(fn=cmd_stop_display)
    u = sub.add_parser("setup", help="bring one to the front and open its login pages again")
    u.add_argument("instance", nargs="?")
    u.add_argument("--forget", action="store_true", help="the extension was reinstalled: learn its new ID")
    u.set_defaults(fn=cmd_setup)
    w = sub.add_parser("adopt", help="make an existing dedicated user-data-dir a single-purpose profile")
    w.add_argument("directory")
    w.add_argument("--purpose", required=True)
    w.add_argument("--home", metavar="URL")
    w.add_argument("--hosts", metavar="A,B")
    w.add_argument("--color", metavar="RRGGBB")
    k = sub.add_parser("close-chrome", help="(run by the logout guard)")
    k.add_argument("instance")
    k.add_argument("pid", type=int)
    k.set_defaults(fn=cmd_close_chrome)
    w.add_argument("--device", help="deviceId of its Claude extension, if known")
    w.set_defaults(fn=cmd_adopt)
    v = sub.add_parser("x", help="run an X command (xdotool, import) with this Chrome in front on the nested display")
    v.add_argument("instance")
    v.add_argument("command", nargs=argparse.REMAINDER)
    v.set_defaults(fn=cmd_x)
    t = sub.add_parser("stop", help="close one nested Chrome; other sessions may be using it")
    t.add_argument("instance", nargs="?")
    t.set_defaults(fn=cmd_stop)
    c = sub.add_parser("clipbridge")
    c.add_argument("host")
    c.add_argument("nested")
    c.set_defaults(fn=cmd_clipbridge)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
