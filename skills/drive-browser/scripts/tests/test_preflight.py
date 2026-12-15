"""preflight.py: stop codes and fix lines (D9, D15), against the local fake app (no browser)."""

import io
import json
import unittest
from contextlib import redirect_stdout

from fakeapp import FakeApp
from helpers import DUMMY_PASSWORD, Cwd, account, make_project, tmpdir

import preflight


def call(*argv, as_json=True):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = preflight.main(list(argv) + (["--json"] if as_json else []))
    out = buf.getvalue()
    return rc, json.loads(out) if as_json else out


class PreflightTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = FakeApp().__enter__()
        cls.d = tmpdir()
        cls.url = f"http://localhost:{cls.app.port}/app"
        creds = account(f"localhost:{cls.app.port}", "admin") + account("localhost", "viewer", "v", "CHANGE_ME")
        cls.proj = make_project(cls.d.name, creds)
        cls.cwd = Cwd(cls.proj)
        cls.cwd.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.cwd.__exit__()
        cls.app.__exit__()
        cls.d.cleanup()

    def test_ok(self):
        rc, rec = call("--url", self.url, "--actors", "admin")
        self.assertEqual((rc, rec["status"], rec["host"], rec["actors"]), (0, "OK", "localhost", ["admin"]))

    def test_manual_server_needs_no_actors(self):
        rc, rec = call("--url", self.url)
        self.assertEqual((rc, rec["status"]), (0, "OK"))

    def test_no_creds_for_an_actor(self):
        for actor, want in (("user", "no account for localhost + user"), ("viewer", "placeholder")):
            rc, rec = call("--url", self.url, "--actors", f"admin,{actor}")
            self.assertEqual((rc, rec["status"]), (2, "NO_CREDS"))
            self.assertIn(want, rec["message"])
            self.assertIn('actor = "' + actor + '"', rec["fix"])
            self.assertNotIn(DUMMY_PASSWORD, json.dumps(rec))

    def test_unreachable(self):
        rc, rec = call("--url", "http://127.0.0.1:9/")
        self.assertEqual((rc, rec["status"]), (2, "UNREACHABLE"))
        self.assertIn("VPN", rec["fix"])

    def test_malformed_url_is_bad_config(self):
        # R2-F23's case: a malformed origin is a BAD_CONFIG stop, never a crash
        for url in ("http://localhost:bad/", "localhost:4200"):
            rc, rec = call("--url", url)
            self.assertEqual((rc, rec["status"]), (2, "BAD_CONFIG"), url)

    def test_list_prints_no_values(self):
        rc, out = call("--list", as_json=False)
        self.assertEqual(rc, 0)
        self.assertIn(f"localhost:{self.app.port}  admin", out)
        self.assertIn("localhost  viewer", out)
        self.assertNotIn(DUMMY_PASSWORD, out)
        self.assertNotIn("agent", out)
        rc, rec = call("--list")
        self.assertEqual(rec["accounts"][0], {"host": f"localhost:{self.app.port}", "actor": "admin"})


if __name__ == "__main__":
    unittest.main()
