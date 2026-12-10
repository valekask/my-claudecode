import importlib.util
import io
import json
import struct
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE.parent / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


result = load("result", "result.py")
render = load("render", "render-report.py")

SCENARIOS = {
    "format": 1, "id": "FNA-1-smoke", "source": "https://tracker.example.test/FNA-1", "target": "dev1",
    "profiles": ["a", "b"],
    "scenarios": [
        {"id": "S1", "title": "Button shown", "actor": "admin", "route": "/users", "covers": ["AC-1"],
         "steps": ["Open Users."], "expected": "The button is shown."},
        {"id": "S2", "title": "No reload loop", "actor": "user", "route": "/workspaces", "covers": ["AC-3"],
         "steps": ["Open Workspaces.", "Reload the page."], "expected": "A sign-in page; no loop."},
        {"id": "S3", "title": "Delete control", "actor": "admin", "route": "/users",
         "steps": ["Open a user."], "expected": "Delete is visible."},
    ],
    "declined_ac": [{"id": "AC-4", "reason": "needs email"}],
}


def png(path, w=40, h=20):
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def quiet(fn, *a, **k):
    with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
        rc = fn(*a, **k)
    return rc, out.getvalue()


class ResultTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.dir = Path(self.d.name)
        self.sc = self.dir / "FNA-1-x-smoke-scenarios.json"
        self.sc.write_text(json.dumps(SCENARIOS))
        self.out = self.dir / "run"

    def tearDown(self):
        self.d.cleanup()

    def filled(self, level="fail"):
        path, doc = result.init(self.sc, self.out, origin="https://dev1.example.test", evidence=level)
        doc["auth"] = {"admin": "LOGGED_IN", "user": "REUSED"}
        doc["environment"]["profiles"] = ["a", "b"]
        s1, s2, s3 = doc["scenarios"]
        s1.update(status="pass", actual="The button is shown.", url="https://dev1.example.test/users")
        del s1["failure"], s1["reason"]
        png(self.out / "assets/smoke/S2-loop.png")
        (self.out / "assets/smoke/S2-console.log").write_text("ERROR 401\n")
        s2.update(status="fail", actual="Reloads without end.", url="https://dev1.example.test/workspaces",
                  failure={"step": 2, "step_text": "Reload the page.", "selector": None,
                           "url": "https://dev1.example.test/login/callback",
                           "console": ["ERROR 401 /rest/user/current (x60)"],
                           "requests": [{"method": "GET", "path": "/rest/user/current", "status": 401, "count": 60}]},
                  evidence=[{"file": "assets/smoke/S2-loop.png", "region": {"selector": "body", "box": [2, 2, 10, 10]},
                             "caption": "Page keeps reloading"}, {"file": "assets/smoke/S2-console.log"}])
        del s2["reason"]
        s3.update(status="skipped", reason="needs a delete — asked, not confirmed (D18)")
        del s3["failure"]
        doc["created"] = [{"what": "user", "name": "agent-u-1", "url": "https://dev1.example.test/users"}]
        path.write_text(json.dumps(doc))
        return path

    def test_init_skeleton(self):
        path, doc = result.init(self.sc, self.out, evidence="full")
        self.assertEqual(path.name, "FNA-1-x-smoke-result.json")
        self.assertEqual(doc["scenarios_file"], "../FNA-1-x-smoke-scenarios.json")
        self.assertEqual(doc["target"]["name"], "dev1")
        self.assertEqual(doc["declined_ac"], SCENARIOS["declined_ac"])
        self.assertEqual(doc["environment"]["profiles_expected"], ["a", "b"])
        self.assertTrue(all(s["status"] == "blocked" and s["reason"] == "not run" for s in doc["scenarios"]))
        errs, warns = result.validate(doc, path.parent, True, SCENARIOS)
        self.assertEqual(errs, [])
        self.assertTrue(any("not run" in w for w in warns))

    def test_finalize_rolls_up_and_validates(self):
        path = self.filled()
        rc, out = quiet(result.finalize, path, True)
        self.assertEqual(rc, 0, out)
        doc = json.loads(path.read_text())
        self.assertEqual(doc["verdict"], "fail")
        self.assertEqual(doc["counts"], {"pass": 1, "fail": 1, "blocked": 0, "skipped": 1, "known": 0})
        self.assertEqual(doc["summary"], "fail — 1 pass, 1 fail, 1 skipped")
        self.assertTrue(doc["finished"])

    def test_roll_up_rules(self):
        doc = {"preflight": {"status": "OK"}, "scenarios": [{"status": "pass"}, {"status": "skipped"}, {"status": "known"}]}
        self.assertEqual(result.roll_up(doc)[1], "pass")
        doc["scenarios"].append({"status": "blocked"})
        self.assertEqual(result.roll_up(doc)[1], "blocked")
        doc["scenarios"].append({"status": "fail"})
        self.assertEqual(result.roll_up(doc)[1], "fail")
        doc["preflight"]["status"] = "NO_CREDS"
        self.assertEqual(result.roll_up(doc)[1], "blocked")

    def test_preflight_stop_blocks_everything(self):
        stop = {"status": "REFUSED", "message": "login refused", "fix": "check [dev1.user]"}
        path, doc = result.init(self.sc, self.out, preflight=stop)
        self.assertEqual(doc["preflight"]["status"], "LOGIN_REFUSED")
        self.assertEqual(doc["verdict"], "blocked")
        self.assertTrue(all(s["reason"] == "preflight" for s in doc["scenarios"]))
        rc, out = quiet(result.report, path, True)
        self.assertEqual(rc, 0, out)
        doc["scenarios"][0].update(status="pass", actual="x", expected="x")
        errs, _ = result.validate(doc, path.parent, True, SCENARIOS)
        self.assertTrue(any("preflight stopped" in e for e in errs))

    def test_secrets_and_limits_are_errors(self):
        path = self.filled()
        quiet(result.finalize, path, True)
        doc = json.loads(path.read_text())
        f = doc["scenarios"][1]["failure"]
        f["url"] = "https://dev1.example.test/login/callback?code=abc&state=x"
        f["console"] = ["x" * 301] + ["e"] * 5
        f["requests"] = [{"method": "GET", "path": "/a?token=1", "status": 200, "headers": {"Cookie": "s"}}]
        doc["scenarios"][0]["url"] = "https://dev1.example.test/#access_token=xyz"
        errs, _ = result.validate(doc, path.parent, True, SCENARIOS)
        joined = "\n".join(errs)
        self.assertIn("failure.url: carries a secret-like query value", joined)
        self.assertIn("(S1).url: carries a secret-like query value", joined)
        self.assertIn("console: max 5 entries", joined)
        self.assertIn("console[0]: must be a string of max 300 chars", joined)
        self.assertIn("no headers or bodies", joined)
        self.assertIn("path: the path only, without a query string", joined)
        self.assertIn("status: only failed requests", joined)

    def test_structure_errors(self):
        path = self.filled()
        quiet(result.finalize, path, True)
        doc = json.loads(path.read_text())
        doc["counts"]["pass"] = 9
        doc["declined_ac"] = []
        doc["scenarios"].pop()
        del doc["scenarios"][1]["failure"]
        doc["evidence_level"] = "none"
        errs, _ = result.validate(doc, path.parent, True, SCENARIOS)
        joined = "\n".join(errs)
        self.assertIn("$.counts", joined)
        self.assertIn("declined_ac: must be the scenario file's declined_ac", joined)
        self.assertIn("missing scenarios from the scenario file: S3", joined)
        self.assertIn("failure: missing", joined)
        self.assertIn("evidence level none — no files", joined)

    def test_missing_evidence_file_and_no_files_flag(self):
        path = self.filled()
        (self.out / "assets/smoke/S2-loop.png").unlink()
        rc, out = quiet(result.finalize, path, True)
        self.assertEqual(rc, 1)
        self.assertIn("not found: assets/smoke/S2-loop.png", out)
        rc, out = quiet(result.report, path, False)
        self.assertEqual(rc, 0, out)

    def test_unknown_top_level_key_is_allowed(self):
        path = self.filled()
        quiet(result.finalize, path, True)
        doc = json.loads(path.read_text())
        doc["tree"] = "abc123"
        self.assertEqual(result.validate(doc, path.parent, True, SCENARIOS)[0], [])

    def test_identity_and_role_keys(self):
        sc = json.loads(self.sc.read_text())
        sc["scenarios"][0].update(role="admin", permissions={"PERM_USER_INVITE": True})
        self.sc.write_text(json.dumps(sc))
        path = self.filled()
        doc = json.loads(path.read_text())
        self.assertEqual(doc["scenarios"][0]["role"], "admin")                       # copied by init
        self.assertEqual(doc["scenarios"][0]["permissions"], {"PERM_USER_INVITE": True})
        self.assertNotIn("role", doc["scenarios"][1])                                # optional
        doc["environment"]["identity"] = {
            "admin": {"permissions": ["PERM_USER_INVITE"], "roles": ["ROLE_ADMIN"]},
            "user": {"permissions": None, "error": "live permissions not read: /userinfo/: HTTP 401"}}
        path.write_text(json.dumps(doc))
        rc, out = quiet(result.finalize, path, True)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("differs live", out)
        # the live set differs from the scenario's permissions → WARN until a role_note is set
        doc = json.loads(path.read_text())
        doc["environment"]["identity"]["admin"]["permissions"] = []
        errs, warns = result.validate(doc, path.parent, True, sc)
        self.assertEqual(errs, [])
        self.assertTrue(any("(S1): actor 'admin' differs live on PERM_USER_INVITE" in w for w in warns), warns)
        doc["scenarios"][0]["role_note"] = ("role admin usually has PERM_USER_INVITE; admin on dev1 lacks it live "
                                            "— judged by the permissions: the button is hidden; AC-1 not proven")
        errs, warns = result.validate(doc, path.parent, True, sc)
        self.assertFalse(any("differs live" in w for w in warns), warns)

    def test_identity_shape_errors(self):
        path = self.filled()
        quiet(result.finalize, path, True)
        doc = json.loads(path.read_text())
        doc["environment"]["identity"] = {"admin": {"permissions": None}, "user": {"permissions": "PERM_A", "token": "x"},
                                          "viewer": {"permissions": [], "roles": "R"}}
        doc["scenarios"][0].update(role="", role_note="", permissions=["PERM_A"])
        errs, _ = result.validate(doc, path.parent, True, SCENARIOS)
        joined = "\n".join(errs)
        self.assertIn("identity.admin: permissions null needs an error", joined)
        self.assertIn("identity.user: only permissions, roles, error are allowed: ['token']", joined)
        self.assertIn("identity.user.permissions: must be a list of strings or null", joined)
        self.assertIn("identity.viewer.roles: must be a list of strings", joined)
        self.assertIn("(S1).role: must be a non-empty string", joined)
        self.assertIn("(S1).role_note: must be a non-empty string", joined)
        self.assertIn("(S1).permissions: must be an object", joined)

    def test_render_report(self):
        path = self.filled(level="full")
        quiet(result.finalize, path, True)
        rc, _ = quiet(render.main, [str(self.out)])
        self.assertEqual(rc, 0)
        html = (self.out / "FNA-1-x-smoke-report.html").read_text()
        self.assertIn("Verdict: FAIL", html)
        self.assertIn("Reload the page.", html)           # steps come from the scenario file
        self.assertIn("GET /rest/user/current", html)     # failure detail
        self.assertIn('class="box"', html)                # region overlay
        self.assertIn("needs email", html)                # declined AC
        self.assertIn("agent-u-1", html)                  # created
        self.assertIn("https://tracker.example.test/FNA-1", html)
        self.assertNotIn("soramaki", html)

    def test_render_identity_permissions_and_role_note(self):
        path = self.filled()
        doc = json.loads(path.read_text())
        doc["environment"]["identity"] = {"admin": {"permissions": ["PERM_DOWNLOAD"], "roles": ["ROLE_ADMIN"]},
                                          "user": {"permissions": None, "error": "live permissions not read: HTTP 401"}}
        doc["scenarios"][0].update(role="admin", permissions={"PERM_USER_INVITE": True, "PERM_DOWNLOAD": True},
                                   role_note="admin on dev1 lacks PERM_USER_INVITE live — judged by the permissions")
        path.write_text(json.dumps(doc))
        quiet(result.finalize, path, True)
        rc, _ = quiet(render.main, [str(path), "--out", str(self.dir / "r.html")])
        self.assertEqual(rc, 0)
        html = (self.dir / "r.html").read_text()
        self.assertIn("admin</span>: 1 permissions; roles <code>ROLE_ADMIN</code>", html)
        self.assertIn("<code>PERM_DOWNLOAD</code>", html)
        self.assertIn("user</span>: not read — live permissions not read: HTTP 401", html)
        self.assertIn("role admin</span>", html)
        self.assertIn('<span class="perm-diff"><code>PERM_USER_INVITE</code> yes — live no</span>', html)
        self.assertIn("<code>PERM_DOWNLOAD</code> yes,", html)  # matches live: not marked
        self.assertIn("<strong>Role note:</strong> admin on dev1 lacks PERM_USER_INVITE live", html)

    def test_render_preflight_stop_and_missing_files(self):
        stop = {"status": "NO_CREDS", "message": "no [dev1.user]", "fix": "add [dev1.user]"}
        path, doc = result.init(self.sc, self.out, preflight=stop)
        doc["scenarios"][0]["evidence"] = [{"file": "assets/smoke/gone.png"}]
        path.write_text(json.dumps(doc))
        rc, _ = quiet(render.main, [str(path), "--out", str(self.dir / "r.html")])
        self.assertEqual(rc, 0)
        html = (self.dir / "r.html").read_text()
        self.assertIn("Preflight stopped: NO_CREDS", html)
        self.assertNotIn("gone.png", html)


if __name__ == "__main__":
    unittest.main()
