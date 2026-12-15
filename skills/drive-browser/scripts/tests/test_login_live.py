"""login.py with a real playwright-cli against the local fake app (skipped when playwright-cli is absent).

Covers: same-host login form (REUSED must not be reported on the sign-in page), IdP on another host with a
callback, REFUSED with the visible error, the attempt limit, a new-user form that must not be filled, and
that the password never reaches stdout or `.playwright-cli/` files.
"""

import io
import json
import os
import shutil
import subprocess
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path

from fakeapp import FakeApp
from helpers import DUMMY_PASSWORD, Cwd, account, make_project, tmpdir

import login

HAVE_PC = shutil.which("playwright-cli") is not None
READY = 'role=button[name="User menu"]'


def call(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = login.main(list(argv))
    return rc, buf.getvalue()


@unittest.skipUnless(HAVE_PC and os.environ.get("TB_SKIP_LIVE") != "1", "playwright-cli not installed")
class LiveLoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = FakeApp(user="agent", password=DUMMY_PASSWORD).__enter__()
        cls.d = tmpdir()
        cls.base = f"http://localhost:{cls.app.port}"
        host = f"localhost:{cls.app.port}"
        cls.proj = make_project(cls.d.name, account(host, "admin") + account(host, "wrong", "agent", "not-it"))
        cls.sessions = []
        cls.cwd = Cwd(cls.proj)  # any .playwright-cli/ files land in the throw-away project
        cls.cwd.__enter__()

    @classmethod
    def tearDownClass(cls):
        for s in cls.sessions:
            subprocess.run(["playwright-cli", f"-s={s}", "close"], capture_output=True, timeout=60)
        cls.cwd.__exit__()
        cls.app.__exit__()
        cls.d.cleanup()

    def session(self):
        s = "tbtest-" + uuid.uuid4().hex[:8]
        self.sessions.append(s)
        return s

    def assert_no_leak(self, *outputs):
        for o in outputs:
            self.assertNotIn(DUMMY_PASSWORD, o)
        for f in Path(self.proj).rglob("*"):
            if f.is_file() and f.suffix in (".yml", ".log", ".json", ".md"):
                self.assertNotIn(DUMMY_PASSWORD, f.read_text(errors="ignore"), f"leak in {f}")

    def test_same_host_form_login_then_reuse(self):
        s = self.session()
        rc1, out1 = call(s, "--url", self.base + "/app", "--actor", "admin", "--ready", READY)
        rc2, out2 = call(s, "--url", self.base + "/app", "--actor", "admin", "--ready", READY)
        self.assertEqual(rc1, 0, out1)
        self.assertTrue(out1.startswith("LOGGED_IN"), out1)
        self.assertTrue(out2.startswith("REUSED"), out2)
        self.assert_no_leak(out1, out2)

    def test_successful_logins_do_not_use_up_the_attempt_limit(self):
        for _ in range(3):  # a caller that reaps its session logs in fresh every time
            rc, out = call(self.session(), "--url", self.base + "/app", "--actor", "admin")
            self.assertEqual(rc, 0, out)
            self.assertTrue(out.startswith("LOGGED_IN"), out)

    def test_wrong_password_is_refused_then_attempt_limit(self):
        s = self.session()
        url = self.base + "/app"
        rc1, out1 = call(s, "--url", url, "--actor", "wrong")
        rc2, out2 = call(s, "--url", url, "--actor", "wrong")
        rc3, out3 = call(s, "--url", url, "--actor", "wrong", "--json")
        self.assertEqual(rc1, 1)
        self.assertTrue(out1.startswith("REFUSED"), out1)
        self.assertIn("Invalid username or password", out1)
        self.assertIn("+ wrong account", out1)
        self.assertTrue(out2.startswith("REFUSED"), out2)
        rec = json.loads(out3)
        self.assertEqual(rec["status"], "LOGIN_FAILED")
        self.assertIn("attempt limit", rec["message"])
        self.assertIn("--reset-attempts", rec["fix"])
        self.assert_no_leak(out1, out2, out3)
        call(s, "--url", url, "--actor", "wrong", "--reset-attempts")  # leave the counter clean

    def test_new_user_form_is_never_filled(self):
        # R2-F2: a logged-in deep link to a form with password fields is not a login form
        s = self.session()
        self.assertEqual(call(s, "--url", self.base + "/app", "--actor", "admin")[0], 0)
        posts = self.app.posts
        rc, out = call(s, "--url", self.base + "/users/new", "--actor", "admin", "--json")
        rec = json.loads(out)
        self.assertEqual((rc, rec["status"]), (1, "LOGIN_FAILED"), out)
        self.assertIn("not a plain login form", rec["message"])
        self.assertEqual(self.app.posts, posts)
        values = subprocess.run(["playwright-cli", f"-s={s}", "--raw", "eval",
                                 "() => [...document.querySelectorAll('input')].map(i => i.value).join('|')"],
                                capture_output=True, text=True, timeout=60).stdout
        self.assertNotIn("agent", values)
        # with the ready marker the page counts as logged in: nothing to fill
        rc, out = call(s, "--url", self.base + "/users/new", "--actor", "admin", "--ready", READY)
        self.assertTrue(out.startswith("REUSED"), out)
        self.assertEqual(self.app.posts, posts)

    def test_idp_on_other_host_with_callback(self):
        # The app redirects to its IdP on 127.0.0.1: the account of the --url host is typed there.
        s = self.session()
        rc, out = call(s, "--url", self.base + "/idp-app", "--actor", "admin", "--ready", READY)
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.startswith("LOGGED_IN"), out)
        self.assertIn("signed in on 127.0.0.1", out)
        self.assert_no_leak(out)

    def test_no_account_for_the_host_opens_no_browser(self):
        rc, out = call(self.session(), "--url", f"http://127.0.0.1:{self.app.port}/app", "--actor", "admin")
        self.assertEqual(rc, 2, out)
        self.assertTrue(out.startswith("NO_CREDS"), out)


if __name__ == "__main__":
    unittest.main()
