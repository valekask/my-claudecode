"""login.py with a real playwright-cli against the local fake app (skipped when playwright-cli is absent).

Covers: same-host login form (REUSED must not be reported on the sign-in page), IdP on another host with a
callback, REFUSED with the visible error, the attempt limit, the ready marker, and that the password never
reaches stdout or `.playwright-cli/` files.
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

from fakeapp import TOKEN, FakeApp
from helpers import DUMMY_PASSWORD, EnvPatch, make_project, tmpdir

import login
import tbcontext as tbc

HAVE_PC = shutil.which("playwright-cli") is not None
PROJECT_TOML = 'id = "demo"\n[login]\nstart = "/app"\nready = \'role=button[name="User menu"]\'\n'
# fna-ui style: permissions on /userinfo/, roles on a second endpoint by login, both need the bearer token
IDENTITY_BEARER = ('[identity]\nsource = "/userinfo/"\npermissions = "permissions"\nlogin = "username"\n'
                   'roles_source = "/rest/settings/application/{login}"\nroles = "roles"\n')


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
        port = cls.app.port
        servers = (f'[fake]\norigin = "http://localhost:{port}"\n'
                   f'[idp]\norigin = "http://localhost:{port}"\n')
        creds = (f'[fake.admin]\nlogin = "agent"\npassword = "{DUMMY_PASSWORD}"\n'
                 f'[fake.wrong]\nlogin = "agent"\npassword = "not-the-password"\n')
        cls.proj, cls.cfg = make_project(cls.d.name, PROJECT_TOML + IDENTITY_BEARER, servers, creds)
        cls.sessions = []
        cls.cwd = os.getcwd()
        os.chdir(cls.proj)  # any .playwright-cli/ files land in the throw-away project

    @classmethod
    def tearDownClass(cls):
        for s in cls.sessions:
            subprocess.run(["playwright-cli", f"-s={s}", "close"], capture_output=True, timeout=60)
        os.chdir(cls.cwd)
        cls.app.__exit__()
        cls.d.cleanup()

    def session(self):
        s = "tbtest-" + uuid.uuid4().hex[:8]
        self.sessions.append(s)
        return s

    def env(self, run):
        return EnvPatch(TEST_BROWSER_CONFIG_HOME=self.cfg, TEST_BROWSER_STATE_DIR=Path(self.d.name) / "state",
                        TEST_BROWSER_RUN=run, TEST_BROWSER_USERNAME=None, TEST_BROWSER_PASSWORD=None)

    def assert_no_leak(self, *outputs):
        for o in outputs:
            self.assertNotIn(DUMMY_PASSWORD, o)
        for f in Path(self.proj).rglob("*"):
            if f.is_file() and f.suffix in (".yml", ".log", ".json", ".md"):
                self.assertNotIn(DUMMY_PASSWORD, f.read_text(errors="ignore"), f"leak in {f}")

    def test_same_host_form_login_then_reuse(self):
        s = self.session()
        with self.env("r-same"):
            rc1, out1 = call(s, "--server", "fake", "--actor", "admin")
            rc2, out2 = call(s, "--server", "fake", "--actor", "admin")
        self.assertEqual(rc1, 0, out1)
        self.assertTrue(out1.startswith("LOGGED_IN"), out1)
        self.assertTrue(out2.startswith("REUSED"), out2)
        self.assert_no_leak(out1, out2)

    def set_identity(self, text):
        (self.proj / ".test-browser" / "project.toml").write_text(PROJECT_TOML + text)

    def test_identity_is_read_with_the_page_token_and_cached(self):
        s = self.session()
        with self.env("r-ident"):
            rc, out = call(s, "--server", "fake", "--actor", "admin", "--json")
            rc2, out2 = call(s, "--server", "fake", "--actor", "admin")
        self.assertEqual(rc, 0, out)
        rec = json.loads(out)
        self.assertEqual(rec["status"], "LOGGED_IN")
        self.assertEqual(rec["identity"], {"permissions": ["PERM_A", "PERM_B"], "roles": ["ROLE_PLATFORM"]})
        self.assertTrue(out2.startswith("REUSED"), out2)
        self.assertIn("identity: permissions=PERM_A,PERM_B roles=ROLE_PLATFORM", out2)
        for o in (out, out2):  # the token, the login name and the rest of the answer stay in the page
            for secret in (TOKEN, "agent@example.test", '"agent"', "username"):
                self.assertNotIn(secret, o)
        cached = json.loads((self.proj / ".test-browser/.temp/identity/fake.admin.json").read_text())
        self.assertEqual(cached["permissions"], ["PERM_A", "PERM_B"])
        self.assertNotIn(TOKEN, json.dumps(cached))
        with EnvPatch(TEST_BROWSER_CONFIG_HOME=self.cfg):
            ctx = tbc.context(self.proj, target="fake")
        self.assertEqual(ctx["target"]["identity"]["admin"]["roles"], ["ROLE_PLATFORM"])
        self.assert_no_leak(out, out2)

    def test_identity_cookie_mode_and_unreadable_is_not_a_stop(self):
        s = self.session()
        try:
            self.set_identity('[identity]\nsource = "/me-cookie"\npermissions = "perms"\nauth = "cookie"\n')
            with self.env("r-ident2"):
                rc, out = call(s, "--server", "fake", "--actor", "admin", "--json")
            self.assertEqual(rc, 0, out)
            self.assertEqual(json.loads(out)["identity"], {"permissions": ["PERM_X", "PERM_Y"]})
            # cookie only on a bearer API → 401; and a missing endpoint → 404: a note, never a stop
            for ident, want in (('source = "/userinfo/"\npermissions = "permissions"\nauth = "cookie"\n', "HTTP 401"),
                                ('source = "/nope"\npermissions = "permissions"\n', "HTTP 404"),
                                ('source = "/userinfo/"\npermissions = "permissions"\ntoken = "sessionStorage.x"\n',
                                 "no token at sessionStorage.x")):
                self.set_identity("[identity]\n" + ident)
                with self.env("r-ident2"):
                    rc, out = call(s, "--server", "fake", "--actor", "admin", "--json")
                rec = json.loads(out)
                self.assertEqual((rc, rec["status"]), (0, "REUSED"), out)
                self.assertIsNone(rec["identity"]["permissions"])
                self.assertIn(want, rec["identity"]["error"])
        finally:
            self.set_identity(IDENTITY_BEARER)

    def test_hash_deep_link_opens_after_login(self):
        # The form post redirects to /app and drops the hash: login.py must open the deep link again.
        s = self.session()
        deep = f"http://localhost:{self.app.port}/app#/ws/agent-stable/x"
        with self.env("r-deep"):
            rc, out = call(s, "--server", "fake", "--actor", "admin", "--url", deep)
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.startswith("LOGGED_IN"), out)
        href = subprocess.run(["playwright-cli", f"-s={s}", "--raw", "eval", "() => location.href"],
                              capture_output=True, text=True, timeout=60).stdout
        self.assertIn("#/ws/agent-stable/x", href)

    def test_successful_logins_do_not_use_up_the_attempt_limit(self):
        outs = []
        with self.env("r-fresh"):
            for _ in range(3):  # a caller that reaps its session logs in fresh every time
                rc, out = call(self.session(), "--server", "fake", "--actor", "admin")
                outs.append(out)
                self.assertEqual(rc, 0, out)
        self.assertTrue(all(o.startswith("LOGGED_IN") for o in outs), outs)

    def test_wrong_password_is_refused_then_attempt_limit(self):
        s = self.session()
        with self.env("r-wrong"):
            rc1, out1 = call(s, "--server", "fake", "--actor", "wrong")
            rc2, out2 = call(s, "--server", "fake", "--actor", "wrong")
            rc3, out3 = call(s, "--server", "fake", "--actor", "wrong", "--json")
        self.assertEqual(rc1, 1)
        self.assertTrue(out1.startswith("REFUSED"), out1)
        self.assertIn("Invalid username or password", out1)
        self.assertIn("fix: check [fake.wrong]", out1)
        self.assertTrue(out2.startswith("REFUSED"), out2)
        rec = json.loads(out3)
        self.assertEqual(rec["status"], "LOGIN_FAILED")
        self.assertIn("attempt limit", rec["message"])
        self.assertIn("--reset-attempts", rec["fix"])
        # the snapshot after a refusal must not show the value either
        snap = subprocess.run(["playwright-cli", f"-s={s}", "snapshot"], capture_output=True, text=True, timeout=60)
        self.assert_no_leak(out1, out2, out3, snap.stdout)

    def test_submit_error_leaves_no_value_in_the_page(self):
        # F3: a submit selector that no longer matches throws after the fill; both fields must be cleared
        s = self.session()
        odd_login = "zz-login-7731"
        creds = self.cfg / "demo" / "credentials.toml"
        toml = self.proj / ".test-browser" / "project.toml"
        old_creds, old_toml = creds.read_text(), toml.read_text()
        creds.write_text(old_creds + f'[fake.odd]\nlogin = "{odd_login}"\npassword = "{DUMMY_PASSWORD}"\n')
        toml.write_text(PROJECT_TOML + 'submit = "#no-such-button"\n' + IDENTITY_BEARER)
        try:
            with self.env("r-odd"):
                rc, out = call(s, "--server", "fake", "--actor", "odd", "--json")
        finally:
            creds.write_text(old_creds)
            toml.write_text(old_toml)
        rec = json.loads(out)
        self.assertEqual((rc, rec["status"]), (1, "LOGIN_FAILED"), out)
        self.assertIn("form fill or submit failed", rec["message"])
        values = subprocess.run(["playwright-cli", f"-s={s}", "--raw", "eval",
                                 "() => [...document.querySelectorAll('input')].map(i => i.value).join('|')"],
                                capture_output=True, text=True, timeout=60).stdout
        snap = subprocess.run(["playwright-cli", f"-s={s}", "snapshot"], capture_output=True, text=True, timeout=60)
        for o in (out, values, snap.stdout):
            self.assertNotIn(odd_login, o)
        self.assert_no_leak(out, values, snap.stdout)

    def test_idp_on_other_host_with_callback(self):
        s = self.session()
        with self.env("r-idp"):
            rc, out = call(s, "--server", "idp", "--actor", "admin", "--route", "/idp-app")
        self.assertEqual(rc, 2, out)  # no [idp.admin] → it must not even reach the browser
        self.assertIn("NO_CREDS", out)
        (self.cfg / "demo" / "credentials.toml").write_text(
            (self.cfg / "demo" / "credentials.toml").read_text()
            + f'[idp.admin]\nlogin = "agent"\npassword = "{DUMMY_PASSWORD}"\n')
        with self.env("r-idp"):
            rc, out = call(s, "--server", "idp", "--actor", "admin", "--route", "/idp-app")
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.startswith("LOGGED_IN"), out)
        self.assert_no_leak(out)

    def test_legacy_shim_contract(self):
        s = self.session()
        env = dict(os.environ, TEST_BROWSER_CONFIG_HOME=str(self.cfg),
                   TEST_BROWSER_STATE_DIR=str(Path(self.d.name) / "state"), TEST_BROWSER_RUN="r-shim",
                   TEST_BROWSER_USERNAME="agent", TEST_BROWSER_PASSWORD=DUMMY_PASSWORD)
        shim = Path(login.__file__).with_name("auth.sh")
        r = subprocess.run(["bash", str(shim), s, f"http://localhost:{self.app.port}/app"],
                           capture_output=True, text=True, env=env, timeout=180, cwd=self.proj)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("LOGGED_IN"), r.stdout)
        env["TEST_BROWSER_PASSWORD"] = "nope"
        s2 = self.session()
        r = subprocess.run(["bash", str(shim), s2, f"http://localhost:{self.app.port}/app"],
                           capture_output=True, text=True, env=env, timeout=180, cwd=self.proj)
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stdout.startswith("FAILED  REFUSED"), r.stdout)
        self.assert_no_leak(r.stdout)


if __name__ == "__main__":
    unittest.main()
