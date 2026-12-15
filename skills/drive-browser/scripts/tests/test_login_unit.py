"""login.py without a browser: credentials.toml, the attempt counter, secret handling, classify, the flow."""

import fcntl
import io
import json
import os
import subprocess
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import DUMMY_PASSWORD, Cwd, account, make_project, tmpdir

import login

URL = "https://dev1.example.test/app"
CREDS = (account("dev1.example.test", "admin") + account("dev1.example.test", "user", "u", "CHANGE_ME")
         + account("localhost:4201", "admin", "local-agent"))


def call(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = login.main(list(argv))
    return rc, buf.getvalue()


class CredentialsTest(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.proj = make_project(self.d.name, CREDS)

    def tearDown(self):
        self.d.cleanup()

    def find(self, url, actor):
        return login.find_account(url, actor, self.proj)

    def test_account_by_host_and_actor(self):
        self.assertEqual(self.find(URL, "admin"), ("agent", DUMMY_PASSWORD))
        self.assertEqual(self.find("https://DEV1.example.test/x#/y", "admin"), ("agent", DUMMY_PASSWORD))
        self.assertEqual(self.find("http://localhost:4201/", "admin")[0], "local-agent")  # host:port

    def test_missing_account_placeholder_and_file(self):
        for url, actor, want in ((URL, "viewer", "no account for dev1.example.test + viewer"),
                                 (URL, "user", "password is missing or a placeholder"),
                                 ("http://localhost:4200/", "admin", "no account for localhost")):
            with self.assertRaises(login.Stop) as e:
                self.find(url, actor)
            self.assertEqual(e.exception.code, "NO_CREDS")
            self.assertIn(want, e.exception.message)
            self.assertIn("[[account]] host =", e.exception.fix)
        (self.proj / ".test-browser" / "credentials.toml").unlink()
        with self.assertRaises(login.Stop) as e:
            self.find(URL, "admin")
        self.assertEqual(e.exception.code, "NO_CREDS")

    def test_duplicate_and_bad_shape_are_bad_config(self):
        f = self.proj / ".test-browser" / "credentials.toml"
        for text in (CREDS + account("dev1.example.test", "admin"), '[account]\nhost = "x"\n',
                     '[[account]]\nhost = "dev1.example.test"\nlogin = "a"\n'):
            f.write_text(text)
            with self.assertRaises(login.Stop) as e:
                self.find(URL, "admin")
            self.assertEqual(e.exception.code, "BAD_CONFIG", text)

    def test_bad_toml_error_hides_values(self):
        (self.proj / ".test-browser" / "credentials.toml").write_text(f'[[account]]\npassword = "{DUMMY_PASSWORD}\n')
        with self.assertRaises(login.Stop) as e:
            self.find(URL, "admin")
        self.assertEqual(e.exception.code, "BAD_CONFIG")
        self.assertNotIn(DUMMY_PASSWORD, e.exception.message + e.exception.fix)

    def test_list_gives_hosts_and_actors_only(self):
        path, accounts = login.list_accounts(self.proj)
        self.assertEqual(accounts[0], ("dev1.example.test", "admin"))
        self.assertNotIn("agent", json.dumps(accounts))

    def test_no_creds_stops_before_any_browser(self):
        with Cwd(self.proj), mock.patch.object(login.Browser, "pc", side_effect=AssertionError("browser")):
            rc, out = call("s", "--url", URL, "--actor", "viewer", "--json")
        rec = json.loads(out)
        self.assertEqual((rc, rec["status"], rec["host"]), (2, "NO_CREDS", "dev1.example.test"))

    def test_bad_url_is_bad_config(self):
        for url in ("dev1.example.test/app", "http://localhost:bad/", "ftp://x/"):
            rc, out = call("s", "--url", url, "--actor", "admin", "--json")
            self.assertEqual((rc, json.loads(out)["status"]), (2, "BAD_CONFIG"), url)


class WorktreeFallbackTest(unittest.TestCase):
    def test_a_worktree_uses_the_main_trees_file(self):
        with tmpdir() as d:
            proj = make_project(d, CREDS)
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", "-C", str(proj)]
            (proj / ".gitignore").write_text(".test-browser/credentials.toml\n")
            for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "init"],
                        ["worktree", "add", "-q", str(Path(d) / "wt"), "-b", "wt"]):
                subprocess.run(git + cmd, check=True, capture_output=True)
            wt = Path(d) / "wt"
            self.assertFalse((wt / ".test-browser" / "credentials.toml").exists())
            self.assertEqual(login.find_account(URL, "admin", wt), ("agent", DUMMY_PASSWORD))
            self.assertEqual(login.credentials_file(login.find_tb_dir(wt)).resolve(),
                             (proj / ".test-browser" / "credentials.toml").resolve())


class AttemptCounterTest(unittest.TestCase):
    def test_count_and_fail_closed(self):
        with tmpdir() as d:
            f = Path(d) / "a" / "x.json"
            self.assertEqual(login.attempts_used(f), 0)
            login.set_attempts(f, 2)
            self.assertEqual(login.attempts_used(f), 2)
            for bad in ('{"failed": -3}', '{"failed": true}', '{"failed": "1"}', "[1]", "not json"):  # R2-F8
                f.write_text(bad)
                with self.assertRaises(login.Stop) as e:
                    login.attempts_used(f)
                self.assertIn("--reset-attempts", e.exception.fix)

    def test_lock_makes_a_second_login_of_the_account_wait(self):
        # R2-F7: the lock is held from the count to the outcome; a parallel login waits for it
        with tmpdir() as d:
            f = Path(d) / "x.json"
            order = []

            def other():
                with login.account_lock(f):
                    order.append("other")
            with login.account_lock(f):
                t = threading.Thread(target=other)
                t.start()
                time.sleep(0.3)
                order.append("first done")
            t.join(5)
            self.assertEqual(order, ["first done", "other"])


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
        r = lg.submit("agent", DUMMY_PASSWORD, "https://x.test")
        self.assertEqual(r, {"ok": True, "still": False, "error": ""})
        self.assertEqual(seen["argv"][:2], ("run-code", "--filename"))
        self.assertNotIn(DUMMY_PASSWORD, " ".join(seen["argv"]))
        self.assertTrue(seen["has_secret"])
        self.assertEqual((seen["mode"], seen["dir_mode"]), ("0o600", "0o700"))
        self.assertFalse(seen["path"].exists())  # removed right after the call

    def test_fill_code_escapes_values_and_checks_the_form(self):
        cfg = {"user": "a'b", "pass": 'q"\\</script>`${x}', "wait": 1, "origin": "https://x.test"}
        js = login.FILL_JS % {"cfg": json.dumps(cfg)}
        self.assertIn(json.dumps(cfg), js)
        # R2-F1: the origin is checked right before the fill; R2-F2: only a plain login form
        before_fill = js[:js.index("await user.fill")]
        self.assertEqual(before_fill.count("here() !== C.origin"), 2)
        self.assertIn("'not-a-login-form'", js)

    def test_redact_hides_both_values_in_any_case(self):
        msg = f"No account for Agent@Example.test (password {DUMMY_PASSWORD})"
        self.assertEqual(login.redact(msg, "agent@example.test", DUMMY_PASSWORD), "No account for *** (password ***)")
        self.assertEqual(login.redact(None, "x"), None)

    def test_parse_result_double_encoded(self):
        self.assertEqual(login._parse_result('"{\\"a\\": 1}"'), {"a": 1})
        self.assertIn("error", login._parse_result("Error: boom"))

    def test_origin(self):
        self.assertEqual(login.origin("HTTPS://Sso.Example.test:443/auth?x=1"), "https://sso.example.test")
        self.assertEqual(login.origin("http://localhost:4201/#/x"), "http://localhost:4201")
        self.assertEqual(login.origin("http://localhost:bad/"), "")
        self.assertEqual(login.origin("chrome-error://chromewebdata/"), "")


class ClassifyTest(unittest.TestCase):
    def setUp(self):
        self.lg = login.Login(login.Browser("s"), "https://app.test/app")

    def test_kinds(self):
        c = lambda st: self.lg.classify({**st, "settled": True})  # noqa: E731
        self.assertEqual(c({"href": "https://app.test/app", "pw": 0}), "in")
        self.assertEqual(c({"href": "https://app.test/signin.jsp", "pw": 1}), "form")  # same-host login page
        self.assertEqual(c({"href": "https://sso.test/auth", "pw": 1}), "form")
        self.assertEqual(c({"href": "https://app.test/login/callback", "pw": 0}), "callback")
        self.assertEqual(c({"href": "https://sso.test/auth", "pw": 0}), "out")
        self.assertEqual(c({"href": "chrome-error://chromewebdata/", "pw": 0}), "unreachable")

    def test_unsettled_or_unprobed_page_is_never_in_nor_a_form(self):
        # R2-F5: a probe without `settled` (a raw poll) is not settled
        c = self.lg.classify
        for st in ({"href": "https://app.test/app", "pw": 0},
                   {"href": "https://app.test/app", "pw": 0, "settled": False},
                   {"href": "https://app.test/app", "pw": -1, "settled": True},
                   {"href": "https://app.test/app", "settled": True},
                   {"href": "https://app.test/signin", "pw": 1, "settled": False}):
            self.assertEqual(c(st), "unsettled", st)

    def test_ready_marker_counts_on_an_unsettled_page(self):
        lg = login.Login(login.Browser("s"), "https://app.test/app", ready="#menu")
        for visible, settled, want in ((True, False, "in"), (False, False, "unsettled"), (False, True, "out"),
                                       (True, True, "in")):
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

    def test_failed_navigation_is_a_stop(self):
        # R2-F6: a failed goto must not leave the old page to be classified
        b = login.Browser("s")
        with mock.patch.object(login.Browser, "exists", lambda self: True), \
                mock.patch.object(login.Browser, "pc", lambda self, *a, timeout=60: (1, "net::ERR_CONNECTION_REFUSED")):
            with self.assertRaises(login.Stop) as e:
                b.go("https://app.test/app")
        self.assertEqual(e.exception.code, "UNREACHABLE")
        self.assertIn("ERR_CONNECTION_REFUSED", e.exception.message)

    def test_manual_poll_uses_settled_probes(self):
        # R2-F5: a loading page during a manual login is not logged in
        lg = login.Login(login.Browser("s"), "https://app.test/app")
        with mock.patch.object(login.Login, "check_session", lambda self: ("form", {})), \
                mock.patch.object(login.Browser, "close", lambda self: None), \
                mock.patch.object(login.Browser, "go", lambda self, url: None), \
                mock.patch.object(login.Login, "settle",
                                  lambda self, max_s=None: {"href": "https://app.test/app", "pw": 0, "settled": False}):
            with self.assertRaises(login.Stop) as e:
                login.manual_login({"url": "https://app.test/app", "host": "app.test"}, lg.b, lg, 0.01)
        self.assertEqual(e.exception.code, "MANUAL_NEEDED")


class FlowTest(unittest.TestCase):
    """run() with a fake browser: what happens around the submit."""

    def setUp(self):
        self.d = tmpdir()
        self.proj = make_project(self.d.name, CREDS)
        self.cwd = Cwd(self.proj)
        self.cwd.__enter__()
        self.closed = []
        self.after = {"href": URL, "pw": 0, "settled": True}
        self.form = {"href": "https://dev1.example.test/signin", "pw": 1, "settled": True}
        patches = [
            mock.patch.object(login.Browser, "pc", lambda b, *a, timeout=60: (0, "")),
            mock.patch.object(login.Browser, "exists", lambda b: True),
            mock.patch.object(login.Browser, "run_code", lambda b, code: {}),
            mock.patch.object(login.Browser, "close", lambda b: self.closed.append(b.session)),
            mock.patch.object(login.Login, "check_session", lambda lg: ("form", self.form)),
            mock.patch.object(login.Login, "settle", lambda lg, max_s=None: self.after),
        ]
        for pt in patches:
            pt.start()
            self.addCleanup(pt.stop)

    def tearDown(self):
        self.cwd.__exit__()
        self.d.cleanup()

    def flow(self, submit, *extra):
        with mock.patch.object(login.Login, "submit", submit):
            rc, out = call("s", "--url", URL, "--actor", "admin", "--json", *extra)
        return rc, json.loads(out)

    def used(self):
        return login.attempts_used(login.attempts_file(URL, "admin"))

    def test_refusal_redacts_and_closes_the_session(self):
        # R2-F3: after a refusal the fields may still hold the values → the session is closed
        err = f"Unknown user AGENT or bad password {DUMMY_PASSWORD}"
        self.after = self.form
        rc, rec = self.flow(lambda lg, u, pw, o: {"ok": True, "typed": True, "still": True, "error": err})
        self.assertEqual((rc, rec["status"]), (1, "REFUSED"))
        self.assertIn("Unknown user *** or bad password ***", rec["message"])
        self.assertNotIn(DUMMY_PASSWORD, json.dumps(rec))
        self.assertEqual(self.closed, ["s"])

    def test_two_refusals_then_the_attempt_limit_then_reset(self):
        self.after = self.form
        refuse = lambda lg, u, pw, o: {"ok": True, "typed": True, "still": True, "error": ""}  # noqa: E731
        self.assertEqual(self.flow(refuse)[1]["status"], "REFUSED")
        self.assertEqual(self.flow(refuse)[1]["status"], "REFUSED")
        rc, rec = self.flow(refuse)
        self.assertEqual(rec["status"], "LOGIN_FAILED")
        self.assertIn("attempt limit", rec["message"])
        self.assertIn("--reset-attempts", rec["fix"])
        self.after = {"href": URL, "pw": 0, "settled": True}
        rc, rec = self.flow(lambda lg, u, pw, o: {"ok": True, "typed": True, "still": False}, "--reset-attempts")
        self.assertEqual(rec["status"], "LOGGED_IN")
        self.assertEqual(self.used(), 0)

    def test_success_resets_and_names_the_sign_in_host(self):
        self.form = {"href": "https://sso.example.test/auth?x=1", "pw": 1, "settled": True}
        seen = {}

        def ok(lg, u, pw, o):
            seen["origin"] = o
            return {"ok": True, "typed": True, "still": False}
        rc, rec = self.flow(ok)
        self.assertEqual((rc, rec["status"]), (0, "LOGGED_IN"))
        self.assertEqual(seen["origin"], "https://sso.example.test")  # R2-F1: only the settled page's origin
        self.assertIn("signed in on sso.example.test", rec["message"])
        self.assertEqual(self.used(), 0)

    def test_nothing_typed_is_not_an_attempt_and_keeps_the_session(self):
        for why in ("not-a-login-form", "origin-changed", "no-user-field"):
            rc, rec = self.flow(lambda lg, u, pw, o, w=why: {"ok": False, "why": w})
            self.assertEqual((rc, rec["status"]), (1, "LOGIN_FAILED"), why)
        self.assertIn("not a plain login form", self.flow(
            lambda lg, u, pw, o: {"ok": False, "why": "not-a-login-form"})[1]["message"])
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.closed, [])

    def test_submit_error_redacts_and_closes(self):
        err = f"locator.fill: Timeout; value agent {DUMMY_PASSWORD}"
        rc, rec = self.flow(lambda lg, u, pw, o: {"ok": False, "why": "submit-error", "typed": True, "error": err})
        self.assertEqual((rc, rec["status"]), (1, "LOGIN_FAILED"))
        self.assertIn("form fill or submit failed", rec["message"])
        self.assertNotIn(DUMMY_PASSWORD, rec["message"])
        self.assertNotIn("agent", rec["message"])
        self.assertEqual((self.closed, self.used()), (["s"], 1))

    def test_browser_timeout_during_submit_closes_the_session(self):
        def boom(lg, u, pw, o):
            raise login.Stop("LOGIN_FAILED", "the browser did not answer in 60 s (run-code)", "close it")
        self.assertEqual(self.flow(boom)[1]["status"], "LOGIN_FAILED")
        self.assertEqual(self.closed, ["s"])

    def test_later_diagnostics_are_redacted(self):
        # R2-F4: a page path after the submit may hold the login
        self.after = {"href": "https://dev1.example.test/users/Agent/welcome", "pw": 0, "settled": False}
        rc, rec = self.flow(lambda lg, u, pw, o: {"ok": True, "typed": True, "still": False})
        self.assertEqual(rec["status"], "LOGIN_FAILED")
        self.assertIn("/users/***/welcome", rec["message"])
        self.assertEqual(self.closed, ["s"])

    def test_the_lock_is_held_during_the_submit(self):
        # R2-F7: a parallel login of the account cannot count or reset while this one is in flight
        def submit(lg, u, pw, o):
            with open(f"{login.attempts_file(URL, 'admin')}.lock", "a") as f:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return {"ok": True, "typed": True, "still": False}
        self.assertEqual(self.flow(submit)[1]["status"], "LOGGED_IN")

    def test_reused_session_types_nothing(self):
        with mock.patch.object(login.Login, "check_session", lambda lg: ("in", self.after)):
            rc, rec = self.flow(lambda *a: self.fail("submit"))
        self.assertEqual((rc, rec["status"]), (0, "REUSED"))


class EntryPointsTest(unittest.TestCase):
    def test_scripts_are_executable(self):
        scripts = Path(login.__file__).resolve().parent
        for name in ("login.py", "preflight.py", "kill-playwright-browsers.sh"):
            self.assertTrue(os.access(scripts / name, os.X_OK), name)


if __name__ == "__main__":
    unittest.main()
