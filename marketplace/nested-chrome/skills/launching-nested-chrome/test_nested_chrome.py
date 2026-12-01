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

    def test_start_warns_about_disabled_extension(self):
        self.state({"disable_reasons": [1]})
        with contextlib.redirect_stderr(io.StringIO()) as err:
            nc.pick_profile(ME)
        self.assertIn("disabled", err.getvalue())


class Harden(Base):
    def test_no_restore_bubble_from_the_running_source_profile(self):
        os.makedirs(os.path.join(self.root, "Default"))
        path = os.path.join(self.root, "Default", "Preferences")
        write_json(path, {"profile": {"exit_type": "Crashed"}})
        nc.harden_prefs(self.root, self.root)
        self.assertEqual(json.load(open(path))["profile"]["exit_type"], "Normal")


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
        for flag in ("--disable-sync", "--allow-browser-signin=false", "--remote-debugging-port=0"):
            self.assertIn(flag, cmd)
        self.assertEqual(cmd[-1], "u")


if __name__ == "__main__":
    unittest.main()
