"""Tests for profile selection and the identity scrub, on synthetic profiles.

    uv run --no-project test_nested_chrome.py
"""

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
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
        for name, fake in (("nested_dir", lambda a: self.build), ("spawn", launched)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        class Args:
            account, profile, fresh, refresh, size, cdp, port = ME, None, False, False, "10x10", False, None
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
        for name, fake in (("nested_dir", lambda a: os.path.dirname(d)), ("spawn", launched)):
            self.addCleanup(setattr, nc, name, getattr(nc, name))
            setattr(nc, name, fake)
        class Args:
            account, profile, fresh, refresh, size, cdp, port = ME, None, False, False, "10x10", False, None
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
        class Args:
            account = ME
        with contextlib.redirect_stdout(out):
            nc.cmd_status(Args)
        self.assertRegex(out.getvalue(), r"(?m)^cdp +off$")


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
        for name, fake in (("nested_dir", lambda a: dest), ("spawn", lambda *a, **k: self.fail("launched"))):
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
