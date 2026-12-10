"""login.py without a browser: credentials, placeholders, attempt counter, --check, secret handling."""

import argparse
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from helpers import DUMMY_PASSWORD, EnvPatch, make_project, tmpdir

import login

PROJECT = 'id = "demo"\n[login]\nstart = "/app"\n'
SERVERS = '[dev1]\norigin = "https://dev1.example.test"\n[dev3]\norigin = "https://dev3.example.test"\nlogin = "manual"\n'
CREDS = f'[dev1.admin]\nlogin = "agent"\npassword = "{DUMMY_PASSWORD}"\n[dev1.user]\nlogin = "u"\npassword = "CHANGE_ME"\n'


def call(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = login.main(list(argv))
    return rc, buf.getvalue()


class CredentialsTest(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.proj, self.cfg = make_project(self.d.name, PROJECT, SERVERS, CREDS)
        self.env = EnvPatch(TEST_BROWSER_CONFIG_HOME=self.cfg, TEST_BROWSER_STATE_DIR=Path(self.d.name) / "state",
                            TEST_BROWSER_USERNAME=None, TEST_BROWSER_PASSWORD=None)
        self.env.__enter__()

    def tearDown(self):
        self.env.__exit__()
        self.d.cleanup()

    def test_check_ok_never_prints_the_value(self):
        rc, out = call("s", "--server", "dev1", "--actor", "admin", "--check", "--dir", str(self.proj))
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("OK"))
        self.assertNotIn(DUMMY_PASSWORD, out)
        self.assertNotIn("agent", out.replace("actor=admin", ""))

    def test_placeholder_is_no_creds_with_fix(self):
        rc, out = call("s", "--server", "dev1", "--actor", "user", "--check", "--dir", str(self.proj))
        self.assertEqual(rc, 2)
        self.assertTrue(out.startswith("NO_CREDS"))
        self.assertIn("fix: add [dev1.user]", out)

    def test_missing_section_and_missing_file(self):
        rc, out = call("s", "--server", "dev1", "--actor", "viewer", "--check", "--dir", str(self.proj), "--json")
        rec = json.loads(out)
        self.assertEqual((rc, rec["status"]), (2, "NO_CREDS"))
        os.remove(self.cfg / "demo" / "credentials.toml")
        rc, out = call("s", "--server", "dev1", "--actor", "admin", "--check", "--dir", str(self.proj))
        self.assertTrue(out.startswith("NO_CREDS"))
        self.assertIn("no credentials file", out)

    def test_unknown_server_is_no_server(self):
        rc, out = call("s", "--server", "nope", "--actor", "admin", "--check", "--dir", str(self.proj))
        self.assertEqual(rc, 2)
        self.assertTrue(out.startswith("NO_SERVER"))

    def test_manual_server_needs_no_credentials(self):
        rc, out = call("s", "--server", "dev3", "--actor", "anyone", "--check", "--dir", str(self.proj))
        self.assertEqual(rc, 0)
        self.assertIn("manual login", out)

    def test_bad_toml_error_hides_values(self):
        (self.cfg / "demo" / "credentials.toml").write_text(f'[dev1.admin]\npassword = "{DUMMY_PASSWORD}\n')
        rc, out = call("s", "--server", "dev1", "--actor", "admin", "--check", "--dir", str(self.proj))
        self.assertTrue(out.startswith("BAD_CONFIG"))
        self.assertNotIn(DUMMY_PASSWORD, out)

    def test_legacy_env_file_chain(self):
        legacy, _ = make_project(Path(self.d.name) / "l", None,
                                 extra={".env.local": f"export TEST_BROWSER_USERNAME='x'\nTEST_BROWSER_PASSWORD=\"{DUMMY_PASSWORD}\"\n"})
        self.assertEqual(login.legacy_credentials(legacy / ".test-browser"), ("x", DUMMY_PASSWORD))
        with EnvPatch(TEST_BROWSER_USERNAME="envu", TEST_BROWSER_PASSWORD="envp"):
            self.assertEqual(login.legacy_credentials(legacy / ".test-browser"), ("envu", "envp"))


class StartUrlTest(unittest.TestCase):
    """--url deep links on --server (regression: a hash route has the path '/' and was dropped)."""

    def setUp(self):
        self.d = tmpdir()
        self.proj, self.cfg = make_project(self.d.name, PROJECT, SERVERS, CREDS)
        self.env = EnvPatch(TEST_BROWSER_CONFIG_HOME=self.cfg, TEST_BROWSER_STATE_DIR=Path(self.d.name) / "state")
        self.env.__enter__()

    def tearDown(self):
        self.env.__exit__()
        self.d.cleanup()

    def start(self, url, route=None):
        a = argparse.Namespace(server="dev1", actor="admin", url=url, route=route, dir=str(self.proj))
        return login.plan(a)["start"]

    def test_hash_route_on_root_path_is_kept(self):
        for url in ("https://dev1.example.test/#/HigprApTW2/agent-stable/x",
                    "https://dev1.example.test#/ws/x",
                    "https://dev1.example.test/ca2/#/dash/1",
                    "https://dev1.example.test/?ws=1"):
            self.assertEqual(self.start(url), url)

    def test_bare_origin_url_falls_back_to_the_start_route(self):
        for url in ("https://dev1.example.test", "https://dev1.example.test/", "https://dev1.example.test/#/"):
            self.assertEqual(self.start(url), "https://dev1.example.test/app")

    def test_route_wins_over_url(self):
        self.assertEqual(self.start("https://dev1.example.test/#/ws/x", route="/users"),
                         "https://dev1.example.test/users")

    def test_open_start_after_login_goes_back_to_the_deep_link(self):
        calls = []

        class FakeBrowser(login.Browser):
            def pc(self, *args, timeout=60):
                calls.append(args)
                return 0, ""

        start = "https://app.test/#/ws/x"
        lg = login.Login(FakeBrowser("s"), start)
        lg.settle = lambda max_s=None: {"href": start}
        self.assertEqual(lg.open_start({"href": start}), {"href": start})
        self.assertEqual(calls, [])  # already there: no navigation
        self.assertEqual(lg.open_start({"href": "https://app.test/"}), {"href": start})
        self.assertEqual(calls, [("goto", start)])


class AttemptsTest(unittest.TestCase):
    def test_count_limit_and_reset(self):
        with tmpdir() as d:
            f = Path(d) / "a.json"
            self.assertEqual(login.attempts_used(f, "r1", "dev1.admin"), 0)
            login.count_attempt(f, "r1", "dev1.admin")
            login.count_attempt(f, "r1", "dev1.admin")
            self.assertEqual(login.attempts_used(f, "r1", "dev1.admin"), 2)
            self.assertEqual(login.attempts_used(f, "r2", "dev1.admin"), 0)  # per run
            self.assertEqual(login.attempts_used(f, "r1", "dev1.user"), 0)  # per account
            login.count_attempt(f, "r1", "dev1.admin", reset=True)
            self.assertEqual(login.attempts_used(f, "r1", "dev1.admin"), 0)


class SecretHandlingTest(unittest.TestCase):
    def test_password_goes_through_a_0600_file_not_argv(self):
        seen = {}

        class FakeBrowser(login.Browser):
            def pc(self, *args, timeout=60):
                seen["argv"] = args
                path = Path(args[-1])
                seen["mode"] = oct(path.stat().st_mode & 0o777)
                seen["dir_mode"] = oct(path.parent.stat().st_mode & 0o777)
                seen["has_secret"] = DUMMY_PASSWORD in path.read_text()
                seen["path"] = path
                return 0, json.dumps(json.dumps({"ok": True, "still": False, "error": ""}))

        lg = login.Login(FakeBrowser("s"), "https://x.test/app")
        r = lg.submit("agent", DUMMY_PASSWORD)
        self.assertEqual(r, {"ok": True, "still": False, "error": ""})
        self.assertEqual(seen["argv"][:2], ("run-code", "--filename"))
        self.assertNotIn(DUMMY_PASSWORD, " ".join(seen["argv"]))
        self.assertTrue(seen["has_secret"])
        self.assertEqual(seen["mode"], "0o600")
        self.assertEqual(seen["dir_mode"], "0o700")
        self.assertFalse(seen["path"].exists())  # removed right after the call

    def test_fill_code_escapes_values(self):
        cfg = {"user": "a'b", "pass": 'q"\\</script>`${x}', "wait": 1, "sel": {"user": None, "pass": None, "submit": None}}
        js = login.FILL_JS % {"cfg": json.dumps(cfg)}
        self.assertIn(json.dumps(cfg), js)

    def test_parse_result_double_encoded(self):
        self.assertEqual(login._parse_result('"{\\"a\\": 1}"'), {"a": 1})
        self.assertIn("error", login._parse_result("Error: boom"))


class IdentityTest(unittest.TestCase):
    CFG = {"source": "/userinfo/", "permissions": "permissions", "login": "username",
           "roles_source": "/rest/settings/application/{login}", "roles": "roles",
           "auth": "auto", "token": "localStorage.access_token"}

    def browser(self, answer):
        seen = {}

        class FakeBrowser(login.Browser):
            def pc(self, *args, timeout=60):
                seen["argv"] = args
                return 0, json.dumps(json.dumps(answer))
        return FakeBrowser("s"), seen

    def test_lists_are_sorted_and_unique_and_config_goes_into_the_code(self):
        b, seen = self.browser({"ok": True, "permissions": ["PERM_B", "PERM_A", "PERM_B"], "roles": ["R2", "R1"]})
        self.assertEqual(login.read_identity(b, self.CFG), {"permissions": ["PERM_A", "PERM_B"], "roles": ["R1", "R2"]})
        self.assertEqual(seen["argv"][0], "run-code")
        self.assertIn('"roles_source": "/rest/settings/application/{login}"', seen["argv"][1])

    def test_roles_error_keeps_the_permissions(self):
        b, _ = self.browser({"ok": True, "permissions": ["P"], "roles_error": "/rest/settings/application/{login}: HTTP 403"})
        self.assertEqual(login.read_identity(b, self.CFG),
                         {"permissions": ["P"], "error": "roles not read: /rest/settings/application/{login}: HTTP 403"})

    def test_no_roles_configured_means_no_roles_key(self):
        b, _ = self.browser({"ok": True, "permissions": ["P"]})
        self.assertEqual(login.read_identity(b, {**self.CFG, "roles": None, "roles_source": None}), {"permissions": ["P"]})

    def test_unreadable_is_a_note(self):
        b, _ = self.browser({"ok": False, "why": "/userinfo/: HTTP 401"})
        self.assertEqual(login.read_identity(b, self.CFG),
                         {"permissions": None, "error": "live permissions not read: /userinfo/: HTTP 401"})

    def test_add_identity_caches_only_a_success(self):
        with tmpdir() as d:
            tb = Path(d) / ".test-browser"
            p = {"mode": "project", "identity": self.CFG, "tb": tb, "server": "dev1", "actor": "admin"}
            b, _ = self.browser({"ok": False, "why": "x"})
            login.add_identity(p, b)
            self.assertFalse((tb / ".temp/identity/dev1.admin.json").exists())
            b, _ = self.browser({"ok": True, "permissions": ["P"], "roles": []})
            login.add_identity(p, b)
            cached = json.loads((tb / ".temp/identity/dev1.admin.json").read_text())
        self.assertEqual((cached["permissions"], cached["roles"]), (["P"], []))
        self.assertTrue(cached["read_at"].endswith("Z"))

    def test_emit_prints_the_identity(self):
        p = {"server": "dev1", "actor": "admin", "identity_live": {"permissions": ["A", "B"], "roles": ["R"]}}
        buf = io.StringIO()
        with redirect_stdout(buf):
            login.emit("REUSED", p, None, "", None, False, "s")
        self.assertIn("identity: permissions=A,B roles=R", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            login.emit("REUSED", {**p, "identity_live": {"permissions": None, "error": "boom"}}, None, "", None, True, "s")
        self.assertEqual(json.loads(buf.getvalue())["identity"], {"permissions": None, "error": "boom"})


class ClassifyTest(unittest.TestCase):
    def setUp(self):
        self.lg = login.Login(login.Browser("s"), "https://app.test/app")

    def test_kinds(self):
        c = self.lg.classify
        self.assertEqual(c({"href": "https://app.test/app", "pw": 0}), "in")
        self.assertEqual(c({"href": "https://app.test/signin.jsp", "pw": 1}), "form")  # same-host login page
        self.assertEqual(c({"href": "https://sso.test/auth", "pw": 1}), "form")
        self.assertEqual(c({"href": "https://app.test/login/callback", "pw": 0}), "callback")
        self.assertEqual(c({"href": "https://sso.test/auth", "pw": 0}), "out")
        self.assertEqual(c({"href": "chrome-error://chromewebdata/", "pw": 0}), "unreachable")


if __name__ == "__main__":
    unittest.main()
