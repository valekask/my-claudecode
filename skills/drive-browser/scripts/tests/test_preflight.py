"""preflight.py: stop codes and fix lines (D9, D15), against the local fake app (no browser)."""

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from fakeapp import FakeApp
from helpers import DUMMY_PASSWORD, EnvPatch, make_project, tmpdir

import preflight


def call(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = preflight.main(list(argv) + ["--json"])
    return rc, json.loads(buf.getvalue())


class PreflightTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = FakeApp(profiles=["sso-stateless", "embedded-auth-server"]).__enter__()
        cls.d = tmpdir()
        p = cls.app.port
        project = ('id = "demo"\n[profiles]\nsource = "/rest/environment"\nfield = "profiles"\n'
                   '[local]\nserve = "npx nx serve demo --port {port}"\nneeds = "a backend on :8080"\n')
        servers = (f'[dev1]\norigin = "http://localhost:{p}"\nwrites = true\n'
                   f'[gw]\norigin = "http://localhost:{p}"\nlogin = "manual"\n'
                   '[local]\norigin = "http://127.0.0.1:9"\n'
                   '[local-4201]\norigin = "http://127.0.0.1:9"\n'
                   '[mybox]\norigin = "http://localhost:9"\n'
                   '[remote]\norigin = "http://remote.invalid:9"\n')
        creds = f'[dev1.admin]\nlogin = "a"\npassword = "{DUMMY_PASSWORD}"\n'
        cls.proj, cls.cfg = make_project(cls.d.name, project, servers, creds)
        cls.env = EnvPatch(TEST_BROWSER_CONFIG_HOME=cls.cfg, TEST_BROWSER_STATE_DIR=Path(cls.d.name) / "s")
        cls.env.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.env.__exit__()
        cls.app.__exit__()
        cls.d.cleanup()

    def run_pf(self, *argv):
        return call("--dir", str(self.proj), *argv)

    def test_ok_with_profiles_match(self):
        rc, rec = self.run_pf("--target", "dev1", "--actors", "admin",
                              "--profiles", "embedded-auth-server,sso-stateless")
        self.assertEqual(rc, 0, rec)
        self.assertEqual(rec["status"], "OK")
        self.assertEqual(rec["target"]["name"], "dev1")
        self.assertTrue(rec["writes"])
        self.assertEqual(sorted(rec["profiles_live"]), ["embedded-auth-server", "sso-stateless"])

    def test_profile_mismatch(self):
        rc, rec = self.run_pf("--target", "dev1", "--profiles", "keycloak")
        self.assertEqual((rc, rec["status"]), (2, "PROFILE_MISMATCH"))
        self.assertIn("expect", rec["message"])
        self.assertIn("missing: ['keycloak']", rec["message"])
        self.assertTrue(rec["fix"])

    def test_expected_profiles_are_a_subset_of_live(self):
        # regression: an exact set match stopped a run on a server with extra profiles
        rc, rec = self.run_pf("--target", "dev1", "--profiles", "sso-stateless")
        self.assertEqual(rc, 0, rec)
        self.assertEqual(sorted(rec["profiles_live"]), ["embedded-auth-server", "sso-stateless"])
        rc, rec = self.run_pf("--target", "dev1", "--profiles", "sso-stateless,keycloak")
        self.assertEqual((rc, rec["status"]), (2, "PROFILE_MISMATCH"))

    def test_expected_profiles_without_a_source_are_bad_config(self):
        # F22: a run with expected profiles must not go on with no way to verify them
        toml = self.proj / ".test-browser" / "project.toml"
        old = toml.read_text()
        toml.write_text('id = "demo"\n')
        try:
            rc, rec = self.run_pf("--target", "dev1", "--profiles", "sso-stateless")
            rc2, rec2 = self.run_pf("--target", "dev1", "--profiles", "")
        finally:
            toml.write_text(old)
        self.assertEqual((rc, rec["status"]), (2, "BAD_CONFIG"))
        self.assertIn("[profiles]", rec["fix"])
        self.assertEqual((rc2, rec2["status"]), (0, "OK"))  # no profiles expected: nothing to verify

    def test_no_creds_for_actor(self):
        rc, rec = self.run_pf("--target", "dev1", "--actors", "admin,user")
        self.assertEqual((rc, rec["status"]), (2, "NO_CREDS"))
        self.assertIn("[dev1.user]", rec["fix"])
        self.assertNotIn(DUMMY_PASSWORD, json.dumps(rec))

    def test_manual_server_skips_creds(self):
        rc, rec = self.run_pf("--target", "gw", "--actors", "nobody")
        self.assertEqual(rc, 0, rec)
        self.assertEqual(rec["login"], "manual")

    def test_unknown_server(self):
        rc, rec = self.run_pf("--target", "dev9")
        self.assertEqual((rc, rec["status"]), (2, "NO_SERVER"))

    def test_local_unreachable_gives_serve_command(self):
        rc, rec = self.run_pf("--target", "local")
        self.assertEqual((rc, rec["status"]), (2, "UNREACHABLE"))
        self.assertIn("start the app: npx nx serve demo --port 9", rec["fix"])
        self.assertIn("a backend on :8080", rec["fix"])

    def test_local_named_and_localhost_servers_give_serve_command_with_port(self):
        # regression: only a server named exactly `local` got the serve line
        for name in ("local-4201", "mybox"):
            rc, rec = self.run_pf("--target", name)
            self.assertEqual((rc, rec["status"]), (2, "UNREACHABLE"), name)
            self.assertIn("start the app: npx nx serve demo --port 9", rec["fix"], name)

    def test_remote_unreachable_gives_no_serve_command(self):
        rc, rec = self.run_pf("--target", "remote")
        self.assertEqual((rc, rec["status"]), (2, "UNREACHABLE"))
        self.assertNotIn("start the app", rec["fix"])

    def test_unreadable_profiles_is_a_note_not_a_stop(self):
        (self.proj / ".test-browser" / "project.toml").write_text(
            'id = "demo"\n[profiles]\nsource = "/app"\nfield = "profiles"\n')  # /app → 302 → html
        try:
            rc, rec = self.run_pf("--target", "dev1", "--profiles", "x")
        finally:
            (self.proj / ".test-browser" / "project.toml").write_text(
                'id = "demo"\n[profiles]\nsource = "/rest/environment"\nfield = "profiles"\n'
                '[local]\nserve = "npx nx serve demo --port {port}"\nneeds = "a backend on :8080"\n')
        self.assertEqual(rc, 0, rec)
        self.assertIsNone(rec["profiles_live"])
        self.assertTrue(any("logged-in session" in n for n in rec["notes"]))


if __name__ == "__main__":
    unittest.main()
