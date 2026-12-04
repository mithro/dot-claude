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
        # Not the grants of real sessions: start revokes and replaces them.
        real = {k: os.environ.pop(k, None) for k in ("CLAUDE_CODE_SESSION_ID", "XDG_RUNTIME_DIR")}
        os.environ["XDG_RUNTIME_DIR"] = self.root
        # Nor the user's real units.
        self.addCleanup(setattr, nc, "run_systemd", nc.run_systemd)
        nc.run_systemd = lambda *cmd: False
        def restore():
            for k, v in real.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v
        self.addCleanup(restore)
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

    def test_copy_does_not_take_the_extensions_device_id_and_login(self):
        # Two copies with the same stored data would be the same device.
        for sub, name in (("Local Extension Settings", nc.CLAUDE_EXT),
                          ("IndexedDB", f"chrome-extension_{nc.CLAUDE_EXT}_0.indexeddb.leveldb"),
                          ("Local Extension Settings", "dhdgffkkebhmkfjojejmpbldmpobfkfo")):
            os.makedirs(os.path.join(self.dest, sub, name))
        write_json(os.path.join(self.dest, "Preferences"), {"extensions": {"settings": {
            nc.CLAUDE_EXT: {"location": 1}, "dhdgffkkebhmkfjojejmpbldmpobfkfo": {"location": 1}}}})
        nc.prune_extensions(self.build)
        self.assertEqual(os.listdir(os.path.join(self.dest, "Local Extension Settings")), ["dhdgffkkebhmkfjojejmpbldmpobfkfo"])
        self.assertEqual(os.listdir(os.path.join(self.dest, "IndexedDB")), [])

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
        for name, fake in (("nested_dir", lambda *a: self.build), ("spawn", launched), ("display_dir", lambda: self.root), ("instances", lambda *a: [self.build if hasattr(self, "build") and not callable(self.build) else os.path.dirname(d)])):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        class Args:
            account, profile, fresh, refresh, size, cdp, port, timeout = ME, None, False, False, "10x10", False, None, 1
            purpose = home = color = hosts = None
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
            self.assertEqual(set(os.listdir(os.path.join(d, sub))), want - {nc.CLAUDE_EXT})
        self.assertEqual(set(os.listdir(os.path.join(d, "Extensions"))) - {"Temp"}, want)
        self.assertEqual(set(os.listdir(os.path.join(d, "IndexedDB"))),
                         {f"chrome-extension_{i}_0.indexeddb.leveldb" for i in want - {nc.CLAUDE_EXT}}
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
        for name, fake in (("nested_dir", lambda *a: os.path.dirname(d)), ("spawn", launched), ("display_dir", lambda: self.root), ("instances", lambda *a: [self.build if hasattr(self, "build") and not callable(self.build) else os.path.dirname(d)])):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        class Args:
            account, profile, fresh, refresh, size, cdp, port, timeout = ME, None, False, False, "10x10", False, None, 1
            purpose = home = color = hosts = None
        with self.assertRaises(InterruptedError), contextlib.redirect_stderr(io.StringIO()):
            nc.cmd_start(Args)
        self.assertEqual([s for s in os.listdir(d) if s.startswith("Sessions")], [])
        prefs = json.load(open(os.path.join(d, "Preferences")))
        self.assertEqual((prefs["profile"]["exit_type"], prefs["pinned_tabs"]), ("Normal", []))

    def test_flags(self):
        cmd = nc.chrome_command("/d", "10x10", None)
        for f in ("--hide-crash-restore-bubble", "--disable-default-apps"):
            self.assertIn(f, cmd)


class Cdp(Base):
    def flags(self, *args):
        return [f for f in nc.chrome_command("/d", "10x10", *args) if "remote-debugging" in f or "automation" in f]

    def test_off_by_default(self):
        self.assertEqual(self.flags(None), [])

    def test_opt_in(self):
        self.assertIn("--remote-debugging-port=0", self.flags(None, True))

    def test_fixed_port_opts_in(self):
        self.assertIn("--remote-debugging-port=1234", self.flags(1234))

    def test_status_lists_cdp_off(self):
        out = io.StringIO()
        state = {"display": 9, "port": None, "ws_path": None, "cdp": False, "chrome": None}
        for name, fake in (("load_state", lambda d: state), ("instances", lambda *a: ["/x/chrome-nested-me"]),
                           ("display_dir", lambda: self.root)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        class Args:
            account = ME
        with contextlib.redirect_stdout(out):
            nc.cmd_status(Args)
        self.assertRegex(out.getvalue(), r"chrome-nested-me .*stopped.* cdp=off")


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

    def find(self, b, device="new"):
        return nc.find_device(b, device, self.dest, timeout=0.2, poll=0.05, tab_timeout=0.3)

    def test_returns_the_new_device(self):
        self.assertEqual(self.find(self.browsers(dev("old", 1), dev("new", 2))), "new")

    def test_profile_with_a_known_id_touches_only_that_id(self):
        b = self.browsers(dev("mine", 2), dev("users", 3), users=self.other)
        self.assertEqual(self.find(b, "mine"), "mine")
        self.assertNotIn("users", b.tabs)

    def test_other_devices_are_never_touched(self):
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

    def test_default_left_on_the_working_chrome(self):
        b = self.browsers(dev("old", 1, use=True), dev("new", 2))
        self.find(b)
        self.assertEqual(b.selected, "new")

    def test_default_put_back_if_it_does_not_work(self):
        b = self.browsers(dev("old", 1, use=True), dev("new", 2), new=self.other)
        with self.assertRaises(nc.NotConnected):
            self.find(b)
        self.assertEqual(b.selected, "old")

class Identify(Base):
    """Finding a new profile's ID without opening anything in other browsers."""

    def identify(self, *lists, before=(), skip=()):
        seq, log = list(lists), []
        def devices(b):
            return [dev(d, t) for d, t in (seq.pop(0) if len(seq) > 1 else seq[0])]
        for name, fake in (("list_devices", devices), ("Browsers", lambda: contextlib.nullcontext()),
                           ("stop_recorded", lambda *a: log.append("stop")), ("IDENTIFY_WAIT", 0.3), ("IDENTIFY_POLL", 0.02),
                           ("launch", lambda *a: log.append("launch") or {"new": 1})):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        class B:
            def close(self): pass
        nc.Browsers = B
        try:
            return nc.identify("/d", {"devices_before": list(before)}, ME, None, set(skip), 0.1), log
        except nc.NotConnected as e:
            return str(e), log

    def test_id_that_goes_and_returns_with_the_chrome(self):
        r, log = self.identify([("me", 1), ("user", 2)], [("user", 2)], [("user", 2), ("me", 3)])
        self.assertEqual((r, log), (({"new": 1}, "me"), ["stop", "launch"]))

    def test_nothing_new_leaves_the_chrome_alone(self):
        r, log = self.identify([("user", 2)], before=[["user", 2]])
        self.assertEqual(log, [])

    def test_stranger_that_connected_meanwhile_is_not_taken_for_ours(self):
        r, log = self.identify([("stranger", 1)])
        self.assertIsInstance(r, str)

    def test_two_that_go_is_ambiguous(self):
        r, log = self.identify([("me", 1), ("user", 2)], [], [("me", 3), ("user", 4)])
        self.assertIsInstance(r, str)

    def test_chrome_is_started_again_even_if_unidentified(self):
        self.assertEqual(self.identify([("stranger", 1)])[1], ["stop", "launch"])

    def test_one_that_goes_but_does_not_return(self):
        r, log = self.identify([("me", 1)], [])
        self.assertIsInstance(r, str)

    def test_known_ids_are_never_candidates(self):
        self.assertEqual(self.identify([("other", 1)], skip=["other"])[1], [])


class Check(Base):
    def setUp(self):
        super().setUp()
        for name in ("identify", "validate"):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
        nc.identify = lambda *a: ({"pid": 2}, "ID")
        class A: refresh = False
        self.args = A

    def check(self):
        return nc.check(self.root, {"pid": 1}, ME, self.args, 1, ())

    def test_identified_once_then_remembered(self):
        nc.validate = lambda *a: "ID"
        self.assertEqual(self.check(), ({"pid": 2}, "ID"))
        self.assertEqual(self.check(), ({"pid": 1}, "ID"))

    def test_id_that_turns_out_not_to_be_ours_is_not_kept(self):
        def refuse(*a):
            raise nc.NotConnected("not in this Chrome")
        nc.validate = refuse
        with self.assertRaises(nc.NotConnected):
            self.check()
        self.assertIsNone(nc.meta(self.root)["device"])


class Isolation(Base):
    def test_tests_cannot_touch_the_grants_of_real_sessions(self):
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", os.environ)
        self.assertTrue(nc.grant_file("x").startswith(self.root))


class PurposeProfile(Base):
    def setUp(self):
        super().setUp()
        self.dest = os.path.join(self.root, "p")
        os.makedirs(os.path.join(self.dest, "Default"))

    def prefs(self, **m):
        nc.set_meta(self.dest, **m)
        nc.harden_prefs(self.dest, self.dest)
        return nc.read_prefs(os.path.join(self.dest, "Default"))

    def test_keeps_session_cookies_and_saved_passwords(self):
        p = self.prefs(purpose="discord")
        self.assertEqual(p["session"]["restore_on_startup"], 1)  # else Chrome drops session cookies
        self.assertTrue(p["credentials_enable_service"])
        self.assertEqual(p["profile"]["name"], "discord (Claude)")

    def test_autofill_translate_and_suggestions_off(self):
        p = self.prefs(purpose="discord")
        self.assertEqual([p["autofill"]["profile_enabled"], p["autofill"]["credit_card_enabled"],
                          p["translate"]["enabled"], p["search"]["suggest_enabled"]], [False] * 4)

    def test_theme_colour(self):
        self.assertEqual(self.prefs(purpose="d", color="5865F2")["browser"]["theme"]["user_color2"], 0xFF5865F2 - (1 << 32))

    def test_no_colour_leaves_the_theme_alone(self):
        self.assertNotIn("theme", self.prefs(purpose="d")["browser"])

    def test_general_profiles_unchanged(self):
        p = self.prefs(profile="Default")
        self.assertEqual(p["session"]["restore_on_startup"], 5)
        self.assertNotIn("credentials_enable_service", p)

    def test_settings_survive_and_are_checked(self):
        class A: home, color, hosts = "https://discord.com/channels/@me", "#5865f2", None
        self.assertEqual(nc.purpose_settings(A), {"home": A.home, "color": "5865f2"})
        for home, color in (("file:///etc/passwd", None), ("javascript:1", None), ("--flag", None), (None, "blue"), (None, "12345")):
            class B: hosts = None
            B.home, B.color = home, color
            with self.assertRaises(SystemExit):
                nc.purpose_settings(B)

    def test_limited_to_its_hosts(self):
        self.assertEqual([c for c in nc.chrome_command(self.dest, "1x1", None) if "proxy" in c], [])
        nc.set_meta(self.dest, purpose="d", hosts=["discord.com"])
        cmd = nc.chrome_command(self.dest, "1x1", None)
        self.assertIn("--proxy-server=socks5://127.0.0.1:9", cmd)
        allowed = next(c for c in cmd if "bypass" in c).split("=", 1)[1].split(";")
        for h in ("<-loopback>", "discord.com", "*.discord.com", "claude.ai", "*.anthropic.com", "*.claudeusercontent.com"):
            self.assertIn(h, allowed)
        self.assertNotIn("*.google.com", allowed)

    def test_hosts_are_checked(self):
        class A: home, color, hosts = None, None, "Discord.com,discord.gg"
        self.assertEqual(nc.purpose_settings(A), {"hosts": ["discord.com", "discord.gg"]})
        for bad in ("*", "com", "a b.com", "x.com;*", "https://x.com", "1.2.3.4", "localhost", ",", "x.com\n*"):
            A.hosts = bad
            with self.assertRaises(SystemExit, msg=bad):
                nc.purpose_settings(A)

    def test_home_must_be_allowed(self):
        class A: home, color, hosts = "https://example.org/", None, "discord.com"
        with self.assertRaises(SystemExit):
            nc.purpose_settings(A)

    def test_home_is_opened_on_launch_only_if_set(self):
        self.assertEqual(nc.home_args(self.dest), [])
        nc.set_meta(self.dest, purpose="d", home="https://discord.com/")
        self.assertEqual(nc.home_args(self.dest), ["https://discord.com/"])


class LogoutGuard(Base):
    def setUp(self):
        super().setUp()
        self.log, self.active = [], False
        self.addCleanup(setattr, nc, "CONFIG_DIR", nc.CONFIG_DIR)
        nc.CONFIG_DIR = self.root
        def fake(*cmd):
            self.log.append(cmd)
            return self.active if "is-active" in cmd else True
        nc.run_systemd = fake
        self.addCleanup(setattr, nc, "unit_of", nc.unit_of)
        nc.unit_of = lambda pid: {10: "app-com.google.Chrome-10.scope", 20: "xephyr.scope"}.get(pid)
        self.dest = os.path.join(self.root, "chrome-purpose-d")
        self.state = {"account": ME, "display": 77, "chrome": 10, "boot_id": nc.boot_id(), "starts": {}}
        nc.save_state(nc.display_dir(), {"display": 77, "xephyr": 20})

    def guard(self):
        nc.ensure_logout_guard(self.dest, self.state)

    def test_stops_before_the_unit_chrome_really_runs_in_and_the_display(self):
        # Chrome moves itself into a scope of its own, so the order has to
        # name that one.
        self.guard()
        cmd = self.log[-1]
        after = next(a for a in cmd if a.startswith("After="))
        for unit in ("app-com.google.Chrome-10.scope", "xephyr.scope", "graphical-session.target"):
            self.assertIn(unit, after)
        for part in ("RemainAfterExit=yes", "BindsTo=app-com.google.Chrome-10.scope"):
            self.assertIn(part, cmd)

    def test_installed_once_per_chrome(self):
        self.active = True
        self.guard()
        self.assertEqual(len(self.log), 1)  # asked only; restarting it would close Chrome

    def test_names_the_chrome_by_pid_so_that_it_never_closes_the_next_one(self):
        self.guard()
        stop = next(a for a in self.log[-1] if a.startswith("ExecStop="))
        self.assertTrue(stop.endswith("close-chrome chrome-purpose-d 10"), stop)

    def test_close_chrome_only_if_it_is_still_that_one(self):
        p = subprocess.Popen(["google-chrome --user-data-dir=x", "60"], executable="/usr/bin/sleep", start_new_session=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait()))
        os.makedirs(self.dest)
        nc.save_state(self.dest, dict(self.state, chrome=p.pid, starts={"chrome": nc.proc_start(p.pid)}))
        closed = []
        self.addCleanup(setattr, nc, "close_chrome", nc.close_chrome)
        nc.close_chrome = lambda dest, st: closed.append(dest)
        class Args: account, instance, pid = ME, "chrome-purpose-d", 10
        nc.cmd_close_chrome(Args)
        self.assertEqual(closed, [])
        Args.pid = p.pid
        nc.cmd_close_chrome(Args)
        self.assertEqual(closed, [self.dest])

    def test_runs_a_copy_that_a_plugin_update_cannot_remove(self):
        self.guard()
        stop = next(a for a in self.log[-1] if a.startswith("ExecStop="))
        script = next(w for w in stop.split() if w.endswith("nested_chrome.py"))
        self.assertTrue(script.startswith(self.root))
        r = subprocess.run([sys.executable, "-I", script, "--help"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_spawned_programs_outlive_the_terminal(self):
        cmd = nc.scoped(["prog", "--flag"])
        self.assertEqual(cmd[-2:], ["prog", "--flag"])
        self.assertIn("--scope", cmd)

    def test_without_systemd_no_scope(self):
        nc.run_systemd = lambda *a: False
        self.assertEqual(nc.scoped(["prog"]), ["prog"])

    def test_without_systemd_start_still_works(self):
        nc.run_systemd = lambda *a: False
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.guard()
        self.assertIn("logout", err.getvalue())


class InNested(Base):
    def test_x_runs_on_the_nested_display_with_that_chrome_raised(self):
        log = []
        for name, fake in (("one_running", lambda a, n: "/d/" + n), ("load_state", lambda d: {"display": 77, "chrome": 1}),
                           ("raise_window", lambda *a: log.append(a)), ("claude_account", lambda: ME)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        out = os.path.join(self.root, "out")
        class A:
            account, instance, command = None, "one", ["sh", "-c", f"echo $DISPLAY:$WAYLAND_DISPLAY: > {out}"]
        with self.assertRaises(SystemExit) as e:
            nc.cmd_x(A)
        with open(out) as f:
            self.assertEqual((e.exception.code, f.read().strip(), log), (0, ":77::", [(77, 1)]))


class Slots(Base):
    """Which Chrome `start` returns. Nothing that runs may ever be closed."""

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.root, "run"))
        self.launched, self.ok, self.asked, self.procs = [], {}, [], []
        self.opened, self.raised, self.window, self.hung, self.killed = [], [], True, False, []
        def launch(dest, account, args):
            self.launched.append(os.path.basename(dest))
            os.makedirs(dest, exist_ok=True)
            return self.process(dest, args.cdp)
        def validate(dest, state, timeout, others=()):
            name = os.path.basename(dest)
            self.asked.append(name)
            if isinstance(self.ok.get(name), list):
                return self.ok[name].pop(0) or self.fail_connect()
            if not self.ok.get(name):
                raise nc.NotConnected("no")
            return self.ok[name]
        def check(dest, state, account, args, timeout, others):
            return state, validate(dest, state, timeout, others)
        self.addCleanup(setattr, nc, "CONFIG_DIR", nc.CONFIG_DIR)
        nc.CONFIG_DIR = self.root
        for name, fake in (("display_dir", lambda: os.path.join(self.root, "run")), ("launch", launch),
                           ("check", check), ("server_display", lambda: 77),
                           ("chrome_ask", self.ask), ("window_up", lambda *a: self.window), ("raise_window", lambda *a: self.raised.append(a)),
                           ("HUNG_AFTER", 0.2), ("close_windows", lambda *a: None)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        self.addCleanup(self.none_closed)
        self.base = "chrome-nested-me-example-invalid"

    def fail_connect(self):
        raise nc.NotConnected("no")

    def none_closed(self):
        dead = [p for p in self.procs if p.poll() is not None and p not in self.killed]
        for p in self.procs:
            if p.poll() is None:
                os.killpg(p.pid, 9)
            p.wait()
        self.assertEqual(dead, [], "start closed a running Chrome")

    def ask(self, dest, *args, timeout=None):
        if self.hung:
            return False
        self.opened.extend(a for a in args if a != "--no-startup-window")
        if args == ("--new-window",):
            self.window = True
        return True

    def process(self, dest, cdp, drop=None, extra=(), display=77, device=None):
        cmd = [c for c in nc.chrome_command(dest, "10x10", None, cdp) if c != drop] + list(extra)
        p = subprocess.Popen(["sh", "-c", "while :; do sleep 60; done", *cmd], start_new_session=True)
        self.procs.append(p)
        state = {"account": ME, "display": display, "port": None, "ws_path": None, "cdp": cdp,
                 "boot_id": nc.boot_id(), "starts": {}, "device": device}
        nc.record(dest, state, "chrome", p.pid)
        threading.Thread(target=p.wait, daemon=True).start()
        return state

    def running(self, suffix="", cdp=False, ok=None, **kw):
        dest = os.path.join(self.root, self.base + suffix)
        os.makedirs(dest)
        self.ok[self.base + suffix] = ok
        self.process(dest, cdp, device=kw.pop("device", ok), **kw)

    def stopped(self, suffix="", source=None):
        dest = os.path.join(self.root, self.base + suffix)
        os.makedirs(dest)
        if source:
            write_json(os.path.join(dest, nc.SOURCE_FILE), source)

    def start(self, fails=False, **kw):
        class Args:
            account, profile, fresh, refresh, size = ME, None, False, False, "10x10"
            purpose = home = color = hosts = None
            cdp, port, timeout, purpose, home, color, hosts = False, None, 1, None, None, None, None
        for k, v in kw.items():
            setattr(Args, k, v)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            if fails:
                with self.assertRaises(SystemExit) as e:
                    nc.cmd_start(Args)
                return e.exception.code, out.getvalue()
            nc.cmd_start(Args)
        return out.getvalue().strip().splitlines()[-1]

    def new(self, suffix):
        self.ok[self.base + suffix] = "NEW"

    def test_running_is_returned(self):
        self.running(ok="A")
        self.assertEqual(self.start(), "deviceId=A")
        self.assertEqual(self.launched, [])

    def test_none_exists_creates_first(self):
        self.new("")
        self.assertEqual(self.start(), "deviceId=NEW")
        self.assertEqual(self.launched, [self.base])

    def test_stopped_profile_started_before_a_new_one_is_made(self):
        self.stopped()
        self.new("")
        self.start()
        self.assertEqual(self.launched, [self.base])

    def test_wrong_setup_left_running_and_a_new_profile_made(self):
        for i, kw in enumerate(({"drop": "--disable-sync"}, {"extra": ["--enable-automation"]}, {"display": 78})):
            self.running("-%d" % (i + 1) if i else "", ok="A", **kw)
        self.new("-4")
        self.assertEqual(self.start(), "deviceId=NEW")
        self.assertEqual((self.launched, self.asked), ([self.base + "-4"], [self.base + "-4"]))

    def test_wrong_one_skipped_right_one_returned(self):
        self.running(ok="A", drop="--disable-sync")
        self.running("-2", ok="B")
        self.assertEqual(self.start(), "deviceId=B")

    def test_cdp_gets_its_own_profile(self):
        self.running(ok="A")
        self.new("-cdp")
        self.start(cdp=True)
        self.assertEqual(self.launched, [self.base + "-cdp"])

    def test_cdp_instance_not_used_without_cdp(self):
        self.running("-cdp", cdp=True, ok="C")
        self.new("")
        self.assertEqual(self.start(), "deviceId=NEW")

    def test_cdp_instance_reused_with_cdp(self):
        self.running("-cdp", cdp=True, ok="C")
        self.assertEqual(self.start(cdp=True), "deviceId=C")

    OPTIONS = f"chrome-extension://{nc.CLAUDE_EXT}/options.html"

    def test_not_responding_is_not_routed_around(self):
        self.running(device="A")
        self.assertEqual((self.start(fails=True)[0], self.launched), (2, []))

    def test_recovers_by_itself_on_second_look(self):
        self.running(ok=[None, "A"], device="A")
        self.assertEqual(self.start(), "deviceId=A")
        self.assertEqual((self.launched, self.opened), ([], []))

    def test_suspended_process_is_resumed(self):
        self.running(ok=[None, "A"], device="A")
        os.killpg(self.procs[0].pid, 19)
        self.start()
        with open(f"/proc/{self.procs[0].pid}/stat") as f:
            self.assertNotEqual(f.read().rsplit(")", 1)[1].split()[0], "T")

    def test_lost_window_is_reopened(self):
        self.running(ok=[None, "A"], device="A")
        self.window = False
        self.start()
        self.assertEqual(self.opened, ["--new-window"])

    def test_hung_chrome_is_restarted_on_its_own_profile(self):
        self.running(ok=[None, "A"], device="A")
        self.hung, self.killed = True, list(self.procs)
        self.assertEqual(self.start(), "deviceId=A")
        self.assertEqual(self.launched, [self.base])
        self.procs[0].wait(5)

    def test_answering_chrome_is_never_restarted(self):
        self.running(device="A")
        self.start(fails=True)
        self.assertEqual(self.launched, [])   # none_closed checks the rest

    def test_hung_chrome_with_the_wrong_setup_is_left_alone(self):
        self.running(device="A", drop="--disable-sync")
        self.hung = True
        self.new("-2")
        self.assertEqual(self.start(), "deviceId=NEW")

    def test_logged_out_raises_the_window_and_opens_the_login(self):
        self.running(device="A")
        self.start(fails=True)
        self.assertEqual((self.opened, len(self.raised)), ([self.OPTIONS], 1))

    def test_new_profile_opens_claude_ai_then_the_extension_in_front(self):
        self.start(fails=True)
        self.assertEqual((self.opened, len(self.raised)), (["https://claude.ai/login", self.OPTIONS], 1))

    def test_asking_again_does_not_open_the_pages_again(self):
        self.running(device="A")
        self.start(fails=True)
        self.start(fails=True)
        self.assertEqual((self.opened, len(self.raised)), ([self.OPTIONS], 2))

    def test_setup_opens_the_pages_again(self):
        self.running(device="A")
        self.start(fails=True)
        class Args:
            account, instance, forget = ME, None, False
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            nc.cmd_setup(Args)
        self.assertEqual(self.opened.count(self.OPTIONS), 2)

    def test_working_second_chrome_returned_when_first_needs_a_login(self):
        self.running(device="A")
        self.running("-2", ok="B")
        self.assertEqual(self.start(), "deviceId=B")
        self.assertEqual(self.opened, [])

    def test_working_chrome_gets_no_pages_and_is_not_raised(self):
        self.running(ok="A")
        self.start()
        self.assertEqual((self.opened, self.raised), ([], []))

    def test_start_grants_the_browser_to_the_calling_session(self):
        self.running(ok="A")
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sid-1"
        self.addCleanup(os.environ.pop, "CLAUDE_CODE_SESSION_ID", None)
        self.start()
        self.assertEqual(nc.load_grant("sid-1"), {"dest": os.path.join(self.root, self.base), "device": "A", "selected": False})

    def test_failed_start_revokes_the_grant(self):
        self.running(device="A")
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sid-1"
        self.addCleanup(os.environ.pop, "CLAUDE_CODE_SESSION_ID", None)
        nc.grant_session("sid-1", "/x", "OLD")
        self.start(fails=True)
        self.assertIsNone(nc.load_grant("sid-1"))

    def records(self):
        dest = os.path.join(self.root, self.base)
        nc.grant_session("a", dest, "A")
        nc.grant_session("b", dest, "A")
        nc.grant_session("c", dest + "-2", "C")

    def left(self):
        return [s for s in "abc" if nc.load_grant(s)]

    def quiet(self, f, **kw):
        class Args:
            account, instance, forget = ME, None, False
        for k, v in kw.items():
            setattr(Args, k, v)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            f(Args)

    def test_stop_deletes_the_records_of_that_chrome_only(self):
        self.running(ok="A")
        self.killed = list(self.procs)
        self.records()
        self.quiet(nc.cmd_stop)
        self.assertEqual(self.left(), ["c"])

    def test_stop_display_deletes_all_records(self):
        self.records()
        nc.save_state(nc.display_dir(), {"display": 77})
        self.addCleanup(setattr, nc, "alive", nc.alive)
        nc.alive = lambda state, key: key == "xephyr"
        self.addCleanup(setattr, nc, "stop_recorded", nc.stop_recorded)
        nc.stop_recorded = lambda *a: None
        self.quiet(nc.cmd_stop_display)
        self.assertEqual(self.left(), [])

    def test_forget_deletes_the_records(self):
        self.running(ok="A")
        self.records()
        class B:
            def close(self): pass
        for name, fake in (("Browsers", B), ("list_devices", lambda b: [])):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        with self.assertRaises(SystemExit):
            self.quiet(nc.cmd_setup, forget=True)
        self.assertEqual(self.left(), ["c"])

    def test_refresh_deletes_the_records(self):
        self.stopped()
        self.ok[self.base] = "NEW"
        self.records()
        self.start(refresh=True)
        self.assertEqual(self.left(), ["c"])

    def test_restarting_a_hung_chrome_keeps_other_sessions_records(self):
        self.running(ok=[None, "A"], device="A")
        self.hung, self.killed = True, list(self.procs)
        self.records()
        self.start()
        self.assertEqual(self.left(), ["a", "b", "c"])

    # Single-purpose profiles
    PURPOSE = "chrome-purpose-discord"

    def purpose(self, ok=None, run=True, **kw):
        dest = os.path.join(self.root, self.PURPOSE)
        os.makedirs(dest)
        self.ok[self.PURPOSE] = ok
        write_json(os.path.join(dest, nc.SOURCE_FILE), {"profile": None, "purpose": "discord", "device": ok})
        if run:
            self.process(dest, False, device=ok, **kw)

    def test_purpose_gets_its_own_chrome(self):
        self.running(ok="A")
        self.purpose(ok="D")
        self.assertEqual(self.start(purpose="discord"), "deviceId=D")
        self.assertEqual(self.launched, [])

    def test_general_start_never_gets_a_purpose_chrome(self):
        self.purpose(ok="D")
        self.new("")
        self.assertEqual(self.start(), "deviceId=NEW")
        self.assertNotIn(self.PURPOSE, self.asked)

    def test_stopped_purpose_profile_is_started(self):
        self.purpose(ok="D", run=False)
        self.assertEqual(self.start(purpose="discord"), "deviceId=D")
        self.assertEqual(self.launched, [self.PURPOSE])

    def test_unknown_purpose_is_not_created_by_accident(self):
        code, _ = self.start(fails=True, purpose="dicsord")
        self.assertIn("--fresh", code)
        self.assertEqual(self.launched, [])

    def test_purpose_created_when_asked(self):
        self.ok[self.PURPOSE] = "D"
        self.assertEqual(self.start(purpose="discord", fresh=True), "deviceId=D")

    def test_purpose_with_wrong_setup_gets_no_second_profile(self):
        # its logins exist only once; it is left running and the user decides
        self.purpose(ok="D", drop="--disable-sync")
        code, _ = self.start(fails=True, purpose="discord")
        self.assertIn("setup", str(code))
        self.assertEqual(self.launched, [])

    def test_purpose_is_never_a_copy_refreshed_or_debugged(self):
        self.purpose(ok="D", run=False)
        for kw in ({"refresh": True}, {"profile": "Default"}, {"cdp": True}, {"port": 1234}):
            self.assertIn("purpose", str(self.start(fails=True, purpose="discord", **kw)[0]), kw)
        self.assertEqual(self.launched, [])

    def test_chrome_running_without_its_host_limit_is_refused(self):
        self.purpose(ok="D")
        nc.set_meta(os.path.join(self.root, self.PURPOSE), hosts=["discord.com"])
        code, _ = self.start(fails=True, purpose="discord")
        self.assertIn("proxy", str(code))
        self.assertEqual(self.launched, [])

    def test_settings_are_not_silently_ignored_while_it_runs(self):
        self.purpose(ok="D")
        for kw in ({"home": "https://discord.com/"}, {"color": "112233"}, {"hosts": "discord.com"}):
            self.assertIn("running", str(self.start(fails=True, purpose="discord", **kw)[0]))

    def test_settings_need_a_purpose(self):
        self.assertIn("--purpose", str(self.start(fails=True, hosts="discord.com")[0]))
        self.assertEqual(self.launched, [])

    def test_status_shows_the_host_limit(self):
        self.purpose(ok="D")
        nc.set_meta(os.path.join(self.root, self.PURPOSE), hosts=["discord.com"])
        out = io.StringIO()
        class Args: account, instance = ME, None
        with contextlib.redirect_stdout(out):
            nc.cmd_status(Args)
        self.assertIn("only discord.com", out.getvalue())

    def test_odd_purpose_names_refused(self):
        for name in ("../x", "A b", "", "-", "x" * 60):
            self.assertTrue(self.start(fails=True, purpose=name, fresh=True), name)
        self.assertEqual(self.launched, [])

    def test_hung_purpose_chrome_restarted_on_its_own_profile(self):
        self.purpose()
        self.ok[self.PURPOSE] = [None, "D"]
        self.hung, self.killed = True, list(self.procs)
        self.assertEqual(self.start(purpose="discord"), "deviceId=D")
        self.assertEqual(self.launched, [self.PURPOSE])

    def test_purpose_login_missing_asks_the_user(self):
        self.purpose(ok=None)
        self.assertEqual(self.start(fails=True, purpose="discord")[0], 2)

    def test_purpose_ids_are_never_taken_for_a_general_profile(self):
        self.purpose(ok="D")
        seen = []
        def check(dest, state, account, args, timeout, others):
            seen.append(others)
            return state, "NEW"
        nc.check = check
        self.start()
        self.assertIn("D", seen[0])

    def test_status_and_stop_know_purpose_chromes(self):
        self.purpose(ok="D")
        self.killed = list(self.procs)
        out = io.StringIO()
        class Args: account, instance = ME, self.PURPOSE
        with contextlib.redirect_stdout(out):
            nc.cmd_status(Args)
            nc.cmd_stop(Args)
        self.assertIn(self.PURPOSE + " running", out.getvalue())
        self.procs[0].wait(5)

    # Closing
    def test_stop_closes_windows_before_signalling(self):
        self.running(ok="A")
        self.killed = list(self.procs)
        log = []
        nc.close_windows = lambda d, pid: log.append((d, pid, self.procs[0].poll()))
        self.quiet(nc.cmd_stop)
        self.assertEqual(log, [(77, self.procs[0].pid, None)])

    def test_stop_display_closes_every_chrome_first(self):
        self.running(ok="A")
        self.purpose(ok="D")
        self.killed = list(self.procs)
        nc.save_state(nc.display_dir(), {"display": 77})
        real, log = nc.alive, []
        self.addCleanup(setattr, nc, "alive", real)
        nc.alive = lambda st, key: True if key == "xephyr" else real(st, key) if key == "chrome" else False
        nc.close_windows = lambda d, pid: log.append(pid)
        stop = nc.stop_recorded
        self.addCleanup(setattr, nc, "stop_recorded", stop)
        nc.stop_recorded = lambda dest, st, keys: stop(dest, st, keys) if keys == nc.BROWSER_KEYS else log.append("display")
        self.quiet(nc.cmd_stop_display)
        self.assertEqual((set(log[:-1]), log[-1]), ({p.pid for p in self.procs}, "display"))

    def test_a_reused_chrome_gets_its_guard(self):
        self.running(ok="A")
        got = []
        self.addCleanup(setattr, nc, "ensure_logout_guard", nc.ensure_logout_guard)
        nc.ensure_logout_guard = lambda dest, st: got.append(st["chrome"])
        self.start()
        self.assertEqual(got, [self.procs[0].pid])

    # Adopting an existing dedicated profile
    def adopt(self, src, device="D", name="discord"):
        class Args: account, directory, purpose, home, color, hosts = ME, src, name, None, None, None
        Args.device = device
        with contextlib.redirect_stdout(io.StringIO()):
            nc.cmd_adopt(Args)

    def old(self):
        src = os.path.join(self.root, "old-discord")
        os.makedirs(os.path.join(src, "Default"))
        write_json(os.path.join(src, "Default", "Preferences"), {"keep": 1})
        return src

    def test_adopt_moves_the_profile_and_keeps_its_id(self):
        src = self.old()
        self.adopt(src)
        dest = os.path.join(self.root, self.PURPOSE)
        self.assertFalse(os.path.exists(src))
        self.assertEqual(nc.meta(dest), {"profile": None, "purpose": "discord", "device": "D"})
        with open(os.path.join(dest, "Default", "Preferences")) as f:
            self.assertEqual(json.load(f), {"keep": 1})

    def test_adopt_refuses_a_profile_in_use(self):
        src = self.old()
        os.symlink("host-1", os.path.join(src, "SingletonLock"))
        with self.assertRaises(SystemExit):
            self.adopt(src)
        self.assertTrue(os.path.isdir(src))

    def test_adopt_refuses_to_overwrite(self):
        self.purpose(ok="D", run=False)
        src = self.old()
        with self.assertRaises(SystemExit):
            self.adopt(src)
        self.assertTrue(os.path.isdir(src))

    def test_adopt_refuses_the_users_own_chrome_and_non_profiles(self):
        os.makedirs(os.path.join(nc.CHROME_DIR, "Default"))
        write_json(os.path.join(nc.CHROME_DIR, "Default", "Preferences"), {})
        empty = os.path.join(self.root, "empty")
        os.makedirs(empty)
        link = os.path.join(self.root, "link")
        os.symlink(nc.CHROME_DIR, link)
        for src in (nc.CHROME_DIR, link, os.path.join(nc.CHROME_DIR, "Default"), empty, os.path.join(self.root, "none")):
            with self.assertRaises(SystemExit):
                self.adopt(src)
        self.assertTrue(os.path.isdir(os.path.join(nc.CHROME_DIR, "Default")))

    def test_device_id_kept_with_the_profile(self):
        self.running(ok="A")
        self.start()
        self.assertEqual(nc.meta(os.path.join(self.root, self.base))["device"], "A")

    def test_never_logged_in_asks_the_user_instead_of_piling_up_profiles(self):
        self.running()
        code, out = self.start(fails=True)
        self.assertEqual((code, self.launched), (2, []))
        self.assertIn("NEEDS USER", out)

    def test_new_one_not_logged_in_exits_2_and_stays_running(self):
        code, out = self.start(fails=True)
        self.assertEqual((code, self.launched), (2, [self.base]))
        self.assertNotIn("deviceId=", out)

    def test_asked_source_must_match(self):
        self.running(ok="A")
        self.stopped("-2", source={"profile": "Profile 2"})
        self.new("-2")
        self.start(profile="Profile 2")
        self.assertEqual((self.launched, self.asked), ([self.base + "-2"], [self.base + "-2"]))

    def test_refresh_of_a_running_profile_refused(self):
        self.running(ok="A")
        self.start(fails=True, refresh=True)
        self.assertEqual(self.launched, [])

    def test_mcp_server_failure_starts_nothing(self):
        self.running(ok="A")
        def broken(*a, **k):
            raise nc.McpError("down")
        nc.check = broken
        code, _ = self.start(fails=True)
        self.assertIn("down", code)
        self.assertEqual(self.launched, [])

    def test_second_start_waits_for_the_first(self):
        self.running(ok="A")
        with nc.start_lock():
            t = threading.Thread(target=self.start)
            t.start()
            t.join(0.5)
            self.assertTrue(t.is_alive())
        t.join(5)
        self.assertEqual(self.asked, [self.base])

    def test_stop_needs_a_name_when_several_run(self):
        self.running(ok="A")
        self.running("-2", ok="B")
        class Args:
            account, instance, forget = ME, None, False
        with self.assertRaises(SystemExit):
            nc.cmd_stop(Args)

    def test_other_accounts_instances_ignored(self):
        os.makedirs(os.path.join(self.root, self.base + "-other"))
        self.new("")
        self.start()
        self.assertEqual(self.launched, [self.base])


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
        for name, fake in (("nested_dir", lambda *a: dest), ("spawn", lambda *a, **k: self.fail("launched")),
                           ("display_dir", lambda: self.root)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        class Args:
            account, profile, fresh, refresh, cdp, port = ME, None, False, False, False, None
            purpose = home = color = hosts = None
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
            nc.cmd_start(Args)
        self.assertFalse(os.path.exists(dest) or os.path.exists(dest + ".partial"))

    def test_launch_flags_disable_sync_and_signin(self):
        cmd = nc.chrome_command("/d", "10x10", None)
        for flag in ("--disable-sync", "--allow-browser-signin=false"):
            self.assertIn(flag, cmd)
        self.assertTrue(all(c.startswith("-") for c in cmd[1:]), "opens no page")


if __name__ == "__main__":
    unittest.main()
