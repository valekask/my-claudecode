"""login.py without a browser: credentials, placeholders, attempt counter, --check, secret handling."""

import argparse
import io
import json
import os
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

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

    def test_deep_link_on_another_origin_is_refused_before_the_credentials(self):
        # F1: --server dev1 with a dev3 URL must never send dev1's credentials to dev3
        for url in ("https://dev3.example.test/users", "https://evil.test/#/ws/x", "/users",
                    "http://dev1.example.test/users"):
            with self.assertRaises(login.Stop, msg=url) as e:
                self.start(url)
            self.assertEqual(e.exception.code, "BAD_CONFIG")
            self.assertIn("https://dev1.example.test", e.exception.fix)
        with mock.patch.object(login, "read_credentials") as rc_:
            rc, out = call("s", "--server", "dev1", "--actor", "admin", "--url", "https://dev3.example.test/x",
                           "--dir", str(self.proj))
        self.assertEqual(rc, 2)
        self.assertTrue(out.startswith("BAD_CONFIG"), out)
        rc_.assert_not_called()

    def test_same_origin_in_another_spelling_is_accepted(self):
        for url in ("https://DEV1.example.test/users", "https://dev1.example.test:443/users"):
            self.assertEqual(self.start(url), url)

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


    def test_claim_is_atomic_across_parallel_logins(self):
        # F6: parallel logins of one account must not pass the limit together, nor lose other counts
        with tmpdir() as d:
            f = Path(d) / "a.json"
            got, barrier = [], threading.Barrier(12)

            def worker(account):
                barrier.wait()
                got.append((account, login.claim_attempt(f, "r1", account)[0]))

            threads = [threading.Thread(target=worker, args=("dev1.admin" if i % 2 else "dev1.user",))
                       for i in range(12)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            for account in ("dev1.admin", "dev1.user"):
                self.assertEqual(sum(ok for a, ok in got if a == account), login.MAX_ATTEMPTS)
                self.assertEqual(login.attempts_used(f, "r1", account), login.MAX_ATTEMPTS)
            self.assertEqual(login.claim_attempt(f, "r1", "dev1.admin"), (False, login.MAX_ATTEMPTS))

    def test_unreadable_counter_fails_closed_and_reset_recovers(self):
        with tmpdir() as d:
            f = Path(d) / "a.json"
            for bad in ("{not json", '{"r1": {"dev1.admin": "x"}}', "[]"):
                f.write_text(bad)
                with self.assertRaises(login.Stop, msg=bad) as e:
                    login.claim_attempt(f, "r1", "dev1.admin")
                self.assertEqual(e.exception.code, "LOGIN_FAILED")
                self.assertIn(str(f), e.exception.fix)
            login.count_attempt(f, "r1", "dev1.admin", reset=True)
            self.assertEqual(login.claim_attempt(f, "r1", "dev1.admin"), (True, 1))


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

    def test_redact_hides_both_values_in_any_case(self):
        msg = f"No account for Agent@Example.test (password {DUMMY_PASSWORD})"
        out = login.redact(msg, "agent@example.test", DUMMY_PASSWORD)
        self.assertEqual(out, "No account for *** (password ***)")
        self.assertEqual(login.redact(None, "x"), None)

    def test_fill_code_clears_fields_and_hides_both_values(self):
        # F2 / F3: the code that holds the secret redacts the login too and clears on an error
        self.assertIn("[C.pass, C.user]", login.FILL_JS)
        self.assertIn("why: 'submit-error'", login.FILL_JS)
        self.assertIn("cleared", login.FILL_JS)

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

    def test_a_browser_timeout_while_reading_is_a_note_not_a_stop(self):
        # F17: a hanging identity endpoint must not turn a good login into LOGIN_FAILED
        class SlowBrowser(login.Browser):
            def pc(self, *args, timeout=60):
                raise login.Stop("LOGIN_FAILED", "the browser did not answer in 60 s (run-code)", "x")

        ident = login.read_identity(SlowBrowser("s"), self.CFG)
        self.assertIsNone(ident["permissions"])
        self.assertIn("did not answer", ident["error"])
        p = {"mode": "project", "identity": self.CFG, "tb": Path("/nonexistent"), "server": "dev1", "actor": "a"}
        login.add_identity(p, SlowBrowser("s"))  # no exception
        self.assertIsNone(p["identity_live"]["permissions"])
        self.assertIn("AbortController", login.IDENTITY_JS)  # each fetch is bounded in the page too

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

    def test_unsettled_or_unprobed_page_is_never_in(self):
        # F10: a redirect loop or a failed probe must not count as logged in
        c = self.lg.classify
        self.assertEqual(c({"href": "https://app.test/app", "pw": 0, "settled": False}), "unsettled")
        self.assertEqual(c({"href": "https://app.test/app", "pw": -1, "settled": True}), "unsettled")
        self.assertEqual(c({"href": "https://app.test/app", "settled": True}), "unsettled")
        self.assertEqual(c({"href": "https://sso.test/auth", "pw": 0, "settled": False}), "unsettled")
        self.assertEqual(c({"href": "https://app.test/app", "pw": 0, "settled": True}), "in")
        self.assertEqual(c({"href": "https://app.test/signin", "pw": 1, "settled": False}), "form")

    def test_ready_marker_counts_on_an_unsettled_page(self):
        lg = login.Login(login.Browser("s"), "https://app.test/app", ready="#menu")
        for visible, settled, want in ((True, False, "in"), (False, False, "unsettled"), (False, True, "out")):
            lg.probe = lambda ready_wait_ms=0, v=visible: {"ready": v}
            self.assertEqual(lg.classify({"href": "https://app.test/app", "pw": 0, "settled": settled}), want)

    def test_settle_marks_the_outcome(self):
        lg = login.Login(login.Browser("s"), "https://app.test/app", settle_s=3)
        seq = iter(["https://app.test/a", "https://app.test/b", "https://app.test/c"])
        lg.probe = lambda ready_wait_ms=0: {"href": next(seq), "pw": 0, "state": "complete"}
        with mock.patch.object(login.time, "sleep"):
            self.assertFalse(lg.settle()["settled"])
            lg.probe = lambda ready_wait_ms=0: {"href": "https://app.test/a", "pw": 0, "state": "complete"}
            self.assertTrue(lg.settle()["settled"])


class FlowTest(unittest.TestCase):
    """run() with a fake browser: what happens after the submit (F2, F3, F11)."""

    START = "https://dev1.example.test/app"

    def setUp(self):
        self.d = tmpdir()
        self.proj, self.cfg = make_project(self.d.name, PROJECT, SERVERS, CREDS)
        self.state = Path(self.d.name) / "state"
        self.env = EnvPatch(TEST_BROWSER_CONFIG_HOME=self.cfg, TEST_BROWSER_STATE_DIR=self.state,
                            TEST_BROWSER_RUN="r1")
        self.env.__enter__()
        self.closed = []
        patches = [
            mock.patch.object(login.Browser, "pc", lambda b, *a, timeout=60: (0, "")),
            mock.patch.object(login.Browser, "run_code", lambda b, code: {}),
            mock.patch.object(login.Browser, "close", lambda b: self.closed.append(b.session)),
            mock.patch.object(login.Login, "check_session",
                              lambda lg: ("form", {"href": "https://dev1.example.test/signin", "pw": 1})),
            mock.patch.object(login.Login, "settle", lambda lg, max_s=None: {"href": self.START, "pw": 0}),
        ]
        for pt in patches:
            pt.start()
            self.addCleanup(pt.stop)

    def tearDown(self):
        self.env.__exit__()
        self.d.cleanup()

    def flow(self, submit, classify="in", finish=("in", {"href": START})):
        with mock.patch.object(login.Login, "submit", submit), \
                mock.patch.object(login.Login, "classify", lambda lg, st: classify), \
                mock.patch.object(login.Login, "finish", lambda lg, st: finish):
            return call("s", "--server", "dev1", "--actor", "admin", "--dir", str(self.proj), "--json")

    def used(self):
        return login.attempts_used(self.state / "login-attempts.json", "r1", "dev1.admin")

    def test_refused_message_hides_the_login_and_the_password(self):
        err = f"Unknown user AGENT or bad password {DUMMY_PASSWORD}"
        rc, out = self.flow(lambda lg, u, pw: {"ok": True, "still": True, "cleared": True, "error": err},
                            classify="form")
        rec = json.loads(out)
        self.assertEqual((rc, rec["status"]), (1, "REFUSED"))
        self.assertIn("Unknown user *** or bad password ***", rec["message"])
        self.assertNotIn(DUMMY_PASSWORD, out)
        self.assertEqual(self.closed, [])

    def test_refusal_whose_fields_were_not_cleared_closes_the_session(self):
        rc, out = self.flow(lambda lg, u, pw: {"ok": True, "still": True, "cleared": False, "error": ""},
                            classify="form")
        self.assertEqual(json.loads(out)["status"], "REFUSED")
        self.assertEqual(self.closed, ["s"])

    def test_submit_error_redacts_and_closes_when_not_cleared(self):
        err = f"locator.click: Timeout; value agent {DUMMY_PASSWORD}"
        rc, out = self.flow(lambda lg, u, pw: {"ok": False, "why": "submit-error", "cleared": False, "error": err})
        rec = json.loads(out)
        self.assertEqual((rc, rec["status"]), (1, "LOGIN_FAILED"))
        self.assertIn("form fill or submit failed", rec["message"])
        self.assertNotIn(DUMMY_PASSWORD, out)
        self.assertNotIn("agent", rec["message"])
        self.assertEqual(self.closed, ["s"])

    def test_browser_timeout_during_submit_closes_the_session(self):
        def boom(lg, u, pw):
            raise login.Stop("LOGIN_FAILED", "the browser did not answer in 60 s (run-code)", "close it")
        rc, out = self.flow(boom)
        self.assertEqual(json.loads(out)["status"], "LOGIN_FAILED")
        self.assertEqual(self.closed, ["s"])

    def test_final_page_must_be_logged_in(self):
        # F11: an intermediate home page is not enough when the deep link then shows a form
        ok = lambda lg, u, pw: {"ok": True, "still": False, "cleared": True, "error": ""}  # noqa: E731
        rc, out = self.flow(ok, finish=("form", {"href": "https://dev1.example.test/signin", "pw": 1}))
        rec = json.loads(out)
        self.assertEqual((rc, rec["status"]), (1, "LOGIN_FAILED"))
        self.assertIn("a login form at dev1.example.test/signin", rec["message"])
        self.assertEqual(self.used(), 1)  # not reset: the login did not end on a logged-in page
        rc, out = self.flow(ok)
        self.assertEqual(json.loads(out)["status"], "LOGGED_IN")
        self.assertEqual(self.used(), 0)


class EntryPointsTest(unittest.TestCase):
    def test_scripts_are_executable(self):
        # F9: the skills call them by path
        scripts = Path(login.__file__).resolve().parent
        for name in ("login.py", "preflight.py", "tbcontext.py", "auth.sh", "kill-playwright-browsers.sh"):
            self.assertTrue(os.access(scripts / name, os.X_OK), name)


if __name__ == "__main__":
    unittest.main()
