"""Tests for profile selection and the identity scrub, on synthetic profiles.

    uv run --no-project test_nested_chrome.py
"""

import contextlib
import io
import json
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import unittest

sys.dont_write_bytecode = True
import nested_chrome as nc

ME = "me@example.invalid"
SECRET = "SECRET-TOKEN-VALUE"


def write_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f)


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(__file__)))
        self.addCleanup(t.cleanup)
        self.root = t.name
        self.addCleanup(setattr, nc, "CHROME_DIR", nc.CHROME_DIR)
        nc.CHROME_DIR = os.path.join(self.root, "chrome")
        os.makedirs(nc.CHROME_DIR)

    def profiles(self, **dirs):
        """dir -> (name, Local State user_name, primary email in Preferences)"""
        cache = {}
        for d, (name, user, primary) in dirs.items():
            cache[d] = {"name": name, "user_name": user}
            path = os.path.join(nc.CHROME_DIR, d)
            os.makedirs(os.path.join(path, "Extensions", nc.CLAUDE_EXT))
            prefs = {"account_info": [{"account_id": "9", "gaia": "9", "email": "other@example.invalid"}]}
            if primary:
                prefs["account_info"].append({"account_id": "1", "gaia": "1", "email": primary})
                prefs["google"] = {"services": {"account_id": "1"}}
            write_json(os.path.join(path, "Preferences"), prefs)
        write_json(os.path.join(nc.CHROME_DIR, "Local State"), {"profile": {"info_cache": cache}})

    def refused(self, *args):
        with self.assertRaises(SystemExit) as e:
            nc.pick_profile(*args)
        return str(e.exception)


class Pick(Base):
    def test_signed_in_profile_wins_over_name(self):
        self.profiles(A=("work", ME, ME), B=(ME, "", ""))
        self.assertEqual(nc.pick_profile(ME)["dir"], "A")

    def test_name_used_when_nothing_signed_in(self):
        self.profiles(A=("x", "other@example.invalid", ""), B=(ME.upper(), "", ""))
        self.assertEqual(nc.pick_profile(ME)["dir"], "B")

    def test_name_of_profile_signed_in_as_someone_else_is_refused(self):
        self.profiles(A=(ME, "other@example.invalid", "other@example.invalid"))
        self.refused(ME)

    def test_account_read_from_preferences(self):
        self.profiles(A=("work", "", ME), B=(ME, "", ""))
        p = nc.pick_profile(ME)
        self.assertEqual((p["dir"], p["chrome_account"]), ("A", ME))

    def test_secondary_google_account_is_not_the_profile_account(self):
        self.profiles(A=("work", "", ""))
        self.refused("other@example.invalid")

    def test_ambiguous(self):
        self.profiles(A=("a", ME, ""), B=("b", ME, ""))
        self.assertIn("2 Chrome profiles", self.refused(ME))

    def test_no_preferences_file(self):
        self.profiles(A=(ME, "", ""))
        os.remove(os.path.join(nc.CHROME_DIR, "A", "Preferences"))
        self.assertEqual(nc.pick_profile(ME)["dir"], "A")


class Extension(Base):
    def state(self, settings):
        self.profiles(A=(ME, "", ""))
        path = os.path.join(nc.CHROME_DIR, "A", "Preferences")
        write_json(path, {"extensions": {"settings": {nc.CLAUDE_EXT: settings}}})
        return next(nc.chrome_profiles())["claude_ext"]

    def test_enabled(self):
        self.assertEqual(self.state({"disable_reasons": []}), "yes")

    def test_disabled_by_user(self):
        self.assertEqual(self.state({"disable_reasons": [1]}), "disabled")


class InstallExtension(Base):
    """ensure_claude_ext on a build dir, with profile A as possible donor."""

    def setUp(self):
        super().setUp()
        self.profiles(A=("donor", "", ""))
        self.donor = os.path.join(nc.CHROME_DIR, "A")
        ext = os.path.join(self.donor, "Extensions", nc.CLAUDE_EXT, "1.0_0")
        os.makedirs(ext)
        write_json(os.path.join(ext, "manifest.json"), {"version": "1.0"})
        data = os.path.join(self.donor, "Local Extension Settings", nc.CLAUDE_EXT)
        os.makedirs(data)
        open(os.path.join(data, "x"), "w").write(SECRET)
        self.entry(self.donor, {"path": nc.CLAUDE_EXT + "/1.0_0", "disable_reasons": [], "location": 1,
                                "serviceworkerevents": ["x"], "preferences": {"a": SECRET}})
        self.build = os.path.join(self.root, "build")
        self.dest = os.path.join(self.build, "Default")
        os.makedirs(self.dest)

    def entry(self, path, value):
        write_json(os.path.join(path, "Preferences"), {
            "extensions": {"settings": {nc.CLAUDE_EXT: value}},
            "protection": {"macs": {"extensions": {"settings": {nc.CLAUDE_EXT: "m", "other": "m"}}}}})

    def ensure(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            nc.ensure_claude_ext(self.build)
        return err.getvalue()

    def prefs(self):
        return json.load(open(os.path.join(self.dest, "Preferences")))

    def result(self):
        return self.prefs()["extensions"]["settings"][nc.CLAUDE_EXT]

    def have(self, *reasons):
        os.makedirs(os.path.join(self.dest, "Extensions", nc.CLAUDE_EXT, "1.0_0"))
        self.entry(self.dest, {"path": "mine", "disable_reasons": list(reasons)})

    def test_user_disabled_is_enabled(self):
        self.have(1)
        self.ensure()
        self.assertEqual(self.result(), {"path": "mine", "disable_reasons": []})

    def test_integrity_hash_of_changed_entry_dropped_others_kept(self):
        self.have(1)
        self.ensure()
        self.assertEqual(self.prefs()["protection"]["macs"]["extensions"]["settings"], {"other": "m"})

    def test_chromes_own_disable_reasons_kept_and_reported(self):
        self.have(1, 2)
        err = self.ensure()
        self.assertEqual(self.result()["disable_reasons"], [2])
        self.assertIn("2", err)

    def test_missing_is_installed_enabled_from_donor(self):
        self.assertEqual(self.ensure(), "")
        self.assertEqual(self.result()["disable_reasons"], [])
        self.assertTrue(os.path.exists(os.path.join(
            self.dest, "Extensions", nc.CLAUDE_EXT, "1.0_0", "manifest.json")))

    def test_donor_login_and_runtime_state_not_copied(self):
        self.ensure()
        self.assertFalse(os.path.exists(os.path.join(self.dest, "Local Extension Settings")))
        self.assertNotIn(SECRET, json.dumps(self.prefs()))
        self.assertNotIn("serviceworkerevents", self.result())

    def test_donor_disabled_by_user_still_serves(self):
        self.entry(self.donor, {"path": nc.CLAUDE_EXT + "/1.0_0", "disable_reasons": [1]})
        self.ensure()
        self.assertEqual(self.result()["disable_reasons"], [])

    def test_donor_disabled_by_chrome_is_not_used(self):
        self.entry(self.donor, {"path": nc.CLAUDE_EXT + "/1.0_0", "disable_reasons": [1024]})
        self.assertIn("Web Store", self.ensure())
        self.assertFalse(os.path.exists(os.path.join(self.dest, "Extensions")))

    def test_path_outside_the_extension_dir_is_not_copied(self):
        self.entry(self.donor, {"path": "../../elsewhere", "disable_reasons": []})
        self.assertIn("Web Store", self.ensure())

    def test_start_enables_it_in_an_existing_nested_profile(self):
        self.have(1)
        def launched(*a, **k):
            raise InterruptedError
        for name, fake in (("nested_dir", lambda a: self.build), ("spawn", launched), ("display_dir", lambda: self.root)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        class Args:
            account, profile, fresh, refresh, size, cdp, port, timeout = ME, None, False, False, "10x10", False, None, 1
        with self.assertRaises(InterruptedError):
            nc.cmd_start(Args)
        self.assertEqual(self.result()["disable_reasons"], [])

    def test_no_chrome_profiles_at_all(self):
        os.remove(os.path.join(nc.CHROME_DIR, "Local State"))
        self.assertIn("Web Store", self.ensure())


class Whitelist(Base):
    def test_only_whitelisted_and_component_extensions_kept(self):
        d = os.path.join(self.root, "Default")
        other, comp, dead, loose = "o" * 32, "c" * 32, "d" * 32, "l" * 32
        keep = {nc.CLAUDE_EXT, "dhdgffkkebhmkfjojejmpbldmpobfkfo", "ddkjiahejlhfcafbddmgiahcphecmpfh"}
        settings = {i: {"location": 1} for i in keep | {other}}
        settings.update({comp: {"location": 5}, dead: {}, "u" * 32: {"location": 4}, "e" * 32: {"location": 6}})
        for i in keep | {other, comp, loose}:
            for sub in ("Extensions", "Local Extension Settings", "Managed Extension Settings"):
                os.makedirs(os.path.join(d, sub, i))
            os.makedirs(os.path.join(d, "IndexedDB", f"chrome-extension_{i}_0.indexeddb.leveldb"))
        os.makedirs(os.path.join(d, "Extensions", "Temp"))
        os.makedirs(os.path.join(d, "IndexedDB", "https_site_0.indexeddb.leveldb"))
        write_json(os.path.join(d, "Preferences"), {"extensions": {"settings": settings},
                   "protection": {"macs": {"extensions": {"settings": {i: "m" for i in settings}}}}})
        nc.prune_extensions(self.root)
        prefs = json.load(open(os.path.join(d, "Preferences")))
        want = keep | {comp}
        self.assertEqual(set(prefs["extensions"]["settings"]), want)
        self.assertEqual(set(prefs["protection"]["macs"]["extensions"]["settings"]), want)
        for sub in ("Local Extension Settings", "Managed Extension Settings"):
            self.assertEqual(set(os.listdir(os.path.join(d, sub))), want)
        self.assertEqual(set(os.listdir(os.path.join(d, "Extensions"))) - {"Temp"}, want)
        self.assertEqual(set(os.listdir(os.path.join(d, "IndexedDB"))),
                         {f"chrome-extension_{i}_0.indexeddb.leveldb" for i in want}
                         | {"https_site_0.indexeddb.leveldb"})


class CleanStart(Base):
    def test_every_start_drops_tabs_and_crash_state(self):
        d = os.path.join(self.root, "nested", "Default")
        for s in ("Sessions", "Sessions_Encrypted"):
            os.makedirs(os.path.join(d, s))
            open(os.path.join(d, s, "Tabs_1"), "w").write("x")
        write_json(os.path.join(d, "Preferences"), {"profile": {"exit_type": "Crashed"}, "pinned_tabs": [{"url": "x"}]})
        def launched(*a, **k):
            raise InterruptedError
        for name, fake in (("nested_dir", lambda a: os.path.dirname(d)), ("spawn", launched), ("display_dir", lambda: self.root)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        class Args:
            account, profile, fresh, refresh, size, cdp, port, timeout = ME, None, False, False, "10x10", False, None, 1
        with self.assertRaises(InterruptedError), contextlib.redirect_stderr(io.StringIO()):
            nc.cmd_start(Args)
        self.assertEqual([s for s in os.listdir(d) if s.startswith("Sessions")], [])
        prefs = json.load(open(os.path.join(d, "Preferences")))
        self.assertEqual((prefs["profile"]["exit_type"], prefs["pinned_tabs"]), ("Normal", []))

    def test_flags(self):
        cmd = nc.chrome_command("/d", "10x10", None, [])
        for f in ("--hide-crash-restore-bubble", "--disable-default-apps"):
            self.assertIn(f, cmd)


class Cdp(Base):
    def flags(self, *args):
        return [f for f in nc.chrome_command("/d", "10x10", *args) if "remote-debugging" in f or "automation" in f]

    def test_off_by_default(self):
        self.assertEqual(self.flags(None, []), [])

    def test_opt_in(self):
        self.assertIn("--remote-debugging-port=0", self.flags(None, [], True))

    def test_fixed_port_opts_in(self):
        self.assertIn("--remote-debugging-port=1234", self.flags(1234, []))

    def test_running_without_cdp_is_reported_as_off(self):
        out = io.StringIO()
        state = {"display": 9, "port": None, "ws_path": None, "cdp": False}
        self.addCleanup(setattr, nc, "load_state", nc.load_state)
        nc.load_state = lambda d: state
        self.addCleanup(setattr, nc, "display_dir", nc.display_dir)
        nc.display_dir = lambda: self.root
        class Args:
            account = ME
        with contextlib.redirect_stdout(out):
            nc.cmd_status(Args)
        self.assertRegex(out.getvalue(), r"(?m)^cdp +off$")


class FakeBrowsers:
    """Stands in for Claude Code's browser MCP server. Opening a tab writes its
    ID to the session file of the profile that the selected device runs in."""

    def __init__(self, devices, profiles):
        self.devices, self.profiles = devices, profiles
        self.selected, self.tabs, self.log, self.next = None, {}, [], 1000

    def call(self, name, **a):
        self.log.append(name)
        tabs = self.tabs.setdefault(self.selected, [])
        if name == "list_connected_browsers":
            return json.dumps(self.devices)
        if name == "select_browser":
            self.selected = a["deviceId"]
        elif name == "tabs_create_mcp" or (name == "tabs_context_mcp" and a["createIfEmpty"] and not tabs):
            self.next += 7
            tabs.append(self.next)
            d = os.path.join(self.profiles[self.selected], "Default", "Sessions")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "Session_1"), "ab") as f:
                f.write(b"\0x" + struct.pack("<i", self.next) + b"y")
        elif name == "tabs_close_mcp":
            tabs.remove(a["tabId"])
        return json.dumps({"availableTabs": [{"tabId": t} for t in tabs]})


def dev(i, t, use=False):
    return {"deviceId": i, "connectedAt": t, **({"inUse": True} if use else {})}


class Validate(Base):
    def setUp(self):
        super().setUp()
        self.dest, self.other = os.path.join(self.root, "nested"), os.path.join(self.root, "other")

    def browsers(self, *devices, **profiles):
        return FakeBrowsers(list(devices), {d["deviceId"]: profiles.get(d["deviceId"], self.dest) for d in devices})

    def find(self, b, before=(("old", 1),)):
        return nc.find_device(b, [list(x) for x in before], self.dest, timeout=0.2, poll=0.05, tab_timeout=0.3)

    def test_returns_the_new_device(self):
        self.assertEqual(self.find(self.browsers(dev("old", 1), dev("new", 2))), "new")

    def test_reconnected_device_counts_as_new(self):
        self.assertEqual(self.find(self.browsers(dev("old", 9))), "old")

    def test_devices_connected_before_are_never_touched(self):
        b = self.browsers(dev("old", 1))
        with self.assertRaisesRegex(nc.NotConnected, "did not connect"):
            self.find(b)
        self.assertEqual(set(b.log), {"list_connected_browsers"})

    def test_device_of_another_chrome_is_refused_and_its_tab_closed(self):
        b = self.browsers(dev("new", 2), new=self.other)
        with self.assertRaisesRegex(nc.NotConnected, "not in this Chrome"):
            self.find(b)
        self.assertEqual(b.tabs["new"], [])

    def test_never_loads_or_reads_a_page(self):
        b = self.browsers(dev("new", 2))
        self.find(b)
        self.assertLessEqual(set(b.log), {"list_connected_browsers", "select_browser", "tabs_context_mcp",
                                          "tabs_create_mcp", "tabs_close_mcp"})

    def test_own_tab_closed_and_existing_tabs_left(self):
        b = self.browsers(dev("new", 2))
        b.tabs["new"] = [5]
        self.find(b)
        self.assertEqual(b.tabs["new"], [5])

    def test_known_device_tried_first_so_later_browsers_are_left_alone(self):
        b = self.browsers(dev("known", 2), dev("later", 3), later=self.other)
        self.assertEqual(nc.find_device(b, [], self.dest, first="known", timeout=0.2, poll=0.05, tab_timeout=0.3), "known")
        self.assertNotIn("later", b.tabs)

    def test_previous_selection_restored(self):
        b = self.browsers(dev("old", 1, use=True), dev("new", 2))
        self.find(b)
        self.assertEqual(b.selected, "old")

    def test_wrong_candidate_then_right_one(self):
        self.assertEqual(self.find(self.browsers(dev("right", 2), dev("wrong", 3), wrong=self.other)), "right")


class Reuse(Base):
    def setUp(self):
        super().setUp()
        self.dest = os.path.join(self.root, "nested")
        os.makedirs(os.path.join(self.dest, "Default"))
        self.opened, self.checked, self.spawned, self.procs = [], [], [], {}
        def launched(*a, **k):
            self.spawned.append(a)
            raise InterruptedError
        for name, fake in (("nested_dir", lambda a: self.dest), ("display_dir", lambda: self.root),
                           ("spawn", launched), ("open_urls", lambda *a: self.opened.append(a[-1])),
                           ("check_device", lambda d, s, **k: self.checked.append(s)),
                           ("server_display", lambda: 77)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)

    def running(self, cdp=False, drop=None, extra=(), display=77):
        cmd = [c for c in nc.chrome_command(self.dest, "10x10", None, [], cdp) if c != drop] + list(extra)
        p = subprocess.Popen(["sh", "-c", "while :; do sleep 60; done", *cmd], start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(lambda: os.killpg(p.pid, 9) if p.poll() is None else None)
        state = {"account": ME, "display": display, "port": None, "ws_path": None, "cdp": cdp,
                 "boot_id": nc.boot_id(), "starts": {}, "device": "known"}
        nc.record(self.dest, state, "chrome", p.pid)
        # Reap on exit, as init would: a zombie must not look alive.
        threading.Thread(target=p.wait, daemon=True).start()
        return p

    def start(self, **kw):
        class Args:
            account, profile, fresh, refresh, size = ME, None, False, False, "10x10"
            cdp, port, urls, timeout = False, None, ["https://a.example/"], 1
        for k, v in kw.items():
            setattr(Args, k, v)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            nc.cmd_start(Args)

    def replaced(self, p, **kw):
        with self.assertRaises(InterruptedError):
            self.start(**kw)
        self.assertIsNotNone(p.poll())

    def test_right_chrome_is_reused_validated_and_given_the_urls(self):
        p = self.running()
        self.start()
        self.assertIsNone(p.poll())
        self.assertEqual((self.spawned, self.opened, len(self.checked)), ([], [["https://a.example/"]], 1))

    def test_reuse_without_urls_opens_nothing(self):
        self.running()
        self.start(urls=[])
        self.assertEqual(self.opened, [])

    def test_reuse_keeps_its_session_files(self):
        self.running()
        os.makedirs(os.path.join(self.dest, "Default", "Sessions"))
        self.start()
        self.assertTrue(os.path.isdir(os.path.join(self.dest, "Default", "Sessions")))

    def test_missing_flag_is_replaced(self):
        self.replaced(self.running(drop="--disable-sync"))

    def test_cdp_on_when_not_wanted_is_replaced(self):
        self.replaced(self.running(cdp=True))

    def test_cdp_off_when_wanted_is_replaced(self):
        self.replaced(self.running(), cdp=True)

    def test_cdp_wanted_and_on_is_reused(self):
        p = self.running(cdp=True)
        self.start(cdp=True)
        self.assertIsNone(p.poll())

    def test_automation_flag_is_replaced(self):
        self.replaced(self.running(extra=["--enable-automation"]))

    def test_on_another_display_is_replaced(self):
        self.replaced(self.running(display=78))

    def test_new_copy_never_made_under_a_running_chrome(self):
        for kw in ({"refresh": True}, {"fresh": True}, {"profile": "Profile 2"}):
            p = self.running()
            with self.assertRaises(SystemExit):
                self.start(**kw)
            self.assertIsNone(p.poll())

    def test_second_start_waits_for_the_first(self):
        with nc.start_lock():
            t = threading.Thread(target=self.start)
            self.running()
            t.start()
            t.join(0.5)
            self.assertTrue(t.is_alive())
        t.join(5)
        self.assertEqual(len(self.checked), 1)


class Server(Base):
    """The nested X server lives on its own; browsers come and go."""

    def setUp(self):
        super().setUp()
        self.started = []
        for name, fake in (("display_dir", lambda: self.root), ("spawn", self.spawn),
                           ("x_ready", lambda n: True), ("free_display", lambda: 77)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)

    def spawn(self, cmd, env=None, log=None):
        # A real process whose command line carries the mark alive() looks for.
        key = "Xephyr" if cmd[0] == "Xephyr" else "clipbridge"
        self.started.append(key)
        p = subprocess.Popen(["sh", "-c", "while :; do sleep 60; done", key], start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(lambda: os.killpg(p.pid, 9) if p.poll() is None else None)
        return p.pid

    def test_started_once_and_reused(self):
        a, b = nc.ensure_display("10x10"), nc.ensure_display("10x10")
        self.assertEqual((a["display"], a["xephyr"]), (b["display"], b["xephyr"]))
        self.assertEqual(self.started, ["Xephyr", "clipbridge"])

    def test_dead_bridge_restarted_without_a_new_window(self):
        st = nc.ensure_display("10x10")
        os.killpg(st["clipbridge"], 9)
        os.waitpid(st["clipbridge"], 0)
        nc.ensure_display("10x10")
        self.assertEqual(self.started, ["Xephyr", "clipbridge", "clipbridge"])

    def test_stopping_a_browser_leaves_the_server(self):
        st = nc.ensure_display("10x10")
        dest = os.path.join(self.root, "nested")
        os.makedirs(dest)
        # As an old version recorded it: server pids in the browser's state.
        nc.stop_recorded(dest, {k: st[k] for k in ("xephyr", "clipbridge", "starts", "boot_id")}, nc.BROWSER_KEYS)
        self.assertTrue(nc.alive(st, "xephyr") and nc.alive(st, "clipbridge"))

    def test_window_searched_by_this_chromes_pid(self):
        calls = []
        self.addCleanup(setattr, nc.subprocess, "run", subprocess.run)
        nc.subprocess.run = lambda cmd, **k: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0)
        nc.window_up(77, 4242)
        self.assertIn("4242", calls[0])


class Harden(Base):
    def test_no_restore_bubble_from_the_running_source_profile(self):
        os.makedirs(os.path.join(self.root, "Default"))
        path = os.path.join(self.root, "Default", "Preferences")
        write_json(path, {"profile": {"exit_type": "Crashed"}, "pinned_tabs": [{"url": "https://mail.example/"}],
                          "session": {"startup_urls": ["https://chat.example/"]}})
        nc.harden_prefs(self.root, self.root)
        self.assertEqual(json.load(open(path))["profile"]["exit_type"], "Normal")
        prefs = json.load(open(path))
        self.assertEqual((prefs["pinned_tabs"], prefs["session"]["startup_urls"]), ([], []))


class Scrub(Base):
    def setUp(self):
        super().setUp()
        self.profiles(A=("work", ME, ME))
        self.src = os.path.join(nc.CHROME_DIR, "A")
        for f in ("Sync Data", "GCM Store", "Accounts", "Sync Extension Settings"):
            os.makedirs(os.path.join(self.src, f))
            open(os.path.join(self.src, f, "x"), "w").write(SECRET)
        for f in (".com.google.Chrome.Preferences.abc123", "trusted_vault.pb", "Login Data For Account",
                  "Account Web Data", "passkey_enclave_state", "Google Profile Picture.png"):
            open(os.path.join(self.src, f), "w").write(SECRET)
        prefs = json.load(open(os.path.join(self.src, "Preferences")))
        prefs.update({"keep": {"me": 1}, "sync": {"gaia_id": SECRET}, "gcm": {"a": SECRET},
                      "account_values": {"a": SECRET}, "gaia_cookie": {"a": SECRET},
                      "signin": {"accounts_metadata_dict": {"1": SECRET}}})
        write_json(os.path.join(self.src, "Preferences"), prefs)
        for f in ("Bookmarks", "Bookmarks.bak"):
            write_json(os.path.join(self.src, f), {"roots": {"a": 1}, "sync_metadata": SECRET})
        self.db("Web Data", "token_service", "autofill_sync_metadata", "keywords")
        self.db("Login Data", "sync_entities_metadata", "sync_model_metadata", "logins")
        self.db("Cookies", "cookies")

    def db(self, name, *tables):
        c = sqlite3.connect(os.path.join(self.src, name))
        for t in tables:
            c.execute(f"create table {t} (v)")
            keep = t in ("keywords", "logins", "cookies")
            c.execute(f"insert into {t} values (?)", ("keep" if keep else SECRET,))
        c.commit()
        c.close()

    def build(self):
        b = os.path.join(self.root, "build")
        os.makedirs(b)
        nc.copy_profile(self.src, b)
        nc.scrub_identity(b)
        nc.harden_prefs(b, b)
        return os.path.join(b, "Default")

    def test_no_identity_bytes_left_anywhere(self):
        d = self.build()
        for dp, _, files in os.walk(d):
            for f in files:
                data = open(os.path.join(dp, f), "rb").read()
                self.assertNotIn(SECRET.encode(), data, f)
                if f == "Preferences":
                    self.assertNotIn(ME.encode(), data)

    def test_site_data_kept(self):
        d = self.build()
        for f, t in (("Web Data", "keywords"), ("Login Data", "logins"), ("Cookies", "cookies")):
            c = sqlite3.connect(os.path.join(d, f))
            self.assertEqual(c.execute(f"select v from {t}").fetchall(), [("keep",)])
            c.close()
        prefs = json.load(open(os.path.join(d, "Preferences")))
        self.assertEqual(prefs["keep"], {"me": 1})
        self.assertEqual(prefs["signin"], {"allowed": False, "allowed_on_next_startup": False})
        self.assertEqual(json.load(open(os.path.join(d, "Bookmarks")))["roots"], {"a": 1})

    def test_source_untouched(self):
        def snap():
            return {os.path.join(dp, f): open(os.path.join(dp, f), "rb").read()
                    for dp, _, fs in os.walk(self.src) for f in fs}
        before = snap()
        self.build()
        self.assertEqual(snap(), before)

    def test_unreadable_database_aborts(self):
        open(os.path.join(self.src, "Web Data"), "w").write("not a database" * 200)
        with self.assertRaises(SystemExit):
            self.build()

    def test_corrupt_preferences_aborts(self):
        open(os.path.join(self.src, "Preferences"), "w").write("{")
        with self.assertRaises(SystemExit):
            self.build()

    def test_start_aborts_before_launch_and_leaves_no_copy(self):
        # A failed scrub must never leave a profile holding tokens on disk.
        open(os.path.join(self.src, "Web Data"), "w").write("not a database" * 200)
        dest = os.path.join(self.root, "nested")
        for name, fake in (("nested_dir", lambda a: dest), ("spawn", lambda *a, **k: self.fail("launched")),
                           ("display_dir", lambda: self.root)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        class Args:
            account, profile, fresh, refresh = ME, None, False, False
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
            nc.cmd_start(Args)
        self.assertFalse(os.path.exists(dest) or os.path.exists(dest + ".partial"))

    def test_launch_flags_disable_sync_and_signin(self):
        cmd = nc.chrome_command("/d", "10x10", None, ["u"])
        for flag in ("--disable-sync", "--allow-browser-signin=false"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[-1], "u")


if __name__ == "__main__":
    unittest.main()
