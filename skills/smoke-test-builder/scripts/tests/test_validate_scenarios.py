import copy
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("vs", HERE.parent / "validate-scenarios.py")
vs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vs)

GOOD = {
    "format": 1,
    "id": "FNA-15986-smoke",
    "source": "FNA-15986 spec AC-1..AC-6",
    "target": "dev1",
    "profiles": ["sso-stateless", "embedded-auth-server"],
    "scenarios": [
        {"id": "S1", "title": "Invite users button is shown on embedded", "actor": "admin", "route": "/users",
         "covers": ["AC-1"], "steps": ["Open Admin → Users."], "expected": "The \"Invite users\" button is shown."},
        {"id": "S2", "title": "Cross-server check", "actor": "admin", "route": "/ca2/#/o/w/d",
         "steps": ["Open the dashboard."], "expected": "It loads.", "target": "dev3", "profiles": ["keycloak"]},
    ],
    "declined_ac": [{"id": "AC-4", "reason": "needs email"}],
}


def errors(doc):
    return vs.validate(doc)[0]


class ValidateScenariosTest(unittest.TestCase):
    def test_example_from_the_plan_is_valid(self):
        self.assertEqual(vs.validate(GOOD), ([], []))

    def test_minimal_is_valid(self):
        doc = {"format": 1, "id": "x", "target": "https://dev1.example.test",
               "scenarios": [{"id": "S1", "title": "t", "actor": "a", "route": "/", "steps": ["s"], "expected": "e"}]}
        self.assertEqual(errors(doc), [])

    def test_missing_and_unknown_keys(self):
        doc = copy.deepcopy(GOOD)
        del doc["target"]
        doc["required"] = {}
        doc["scenarios"][0]["selector"] = "#x"
        del doc["scenarios"][0]["expected"]
        e = errors(doc)
        self.assertIn("$.target: missing", e)
        self.assertIn("$.required: unknown key", e)
        self.assertIn("$.scenarios[0] (S1).selector: unknown key", e)
        self.assertIn("$.scenarios[0] (S1).expected: missing", e)

    def test_wrong_format_types_and_route(self):
        doc = copy.deepcopy(GOOD)
        doc["format"] = 2
        doc["scenarios"][0]["steps"] = []
        doc["scenarios"][0]["route"] = "users"
        doc["scenarios"][1]["covers"] = "AC-2"
        e = errors(doc)
        self.assertIn("$.format: must be 1, got 2", e)
        self.assertTrue(any("steps: must be a non-empty list" in x for x in e))
        self.assertTrue(any("route: must start with /" in x for x in e))
        self.assertTrue(any("covers: must be a list" in x for x in e))

    def test_duplicate_ids_and_declined(self):
        doc = copy.deepcopy(GOOD)
        doc["scenarios"][1]["id"] = "S1"
        doc["declined_ac"].append({"id": "AC-4", "reason": "again"})
        doc["declined_ac"].append({"id": "AC-5"})
        e = errors(doc)
        self.assertTrue(any("duplicate id" in x for x in e))
        self.assertTrue(any("AC-4 declined twice" in x for x in e))
        self.assertIn("$.declined_ac[2].reason: missing", e)

    def test_covered_and_declined_is_a_warning(self):
        doc = copy.deepcopy(GOOD)
        doc["declined_ac"].append({"id": "AC-1", "reason": "x"})
        errs, warns = vs.validate(doc)
        self.assertEqual(errs, [])
        self.assertIn("$: AC-1 is both covered by a scenario and declined", warns)

    def test_empty_scenarios_and_not_an_object(self):
        bare = {k: v for k, v in GOOD.items() if k != "declined_ac"}
        self.assertTrue(any(e.startswith("$.scenarios: empty") for e in errors({**bare, "scenarios": []})))
        self.assertTrue(any(e.startswith("$.scenarios: empty")
                            for e in errors({**GOOD, "scenarios": [], "declined_ac": []})))
        self.assertIn("$.scenarios: must be a list", errors({**GOOD, "scenarios": {}}))
        self.assertEqual(errors([]), ["$: the file must hold one JSON object"])

    def test_all_declined_record_is_valid(self):
        # F23: a spec whose only AC needs email → no scenario, every AC declined
        doc = {"format": 1, "id": "x", "target": "dev1", "scenarios": [],
               "declined_ac": [{"id": "AC-1", "reason": "needs email"}]}
        self.assertEqual(vs.validate(doc), ([], []))
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x-smoke-scenarios.json"
            f.write_text(json.dumps(doc))
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(vs.main([str(f)]), 0)
        self.assertIn("0 scenarios, 1 declined — all AC declined, nothing to run", buf.getvalue())

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            good, bad = Path(d) / "g.json", Path(d) / "b.json"
            good.write_text(json.dumps(GOOD))
            bad.write_text(json.dumps({**GOOD, "format": 3}))
            for path, rc_want, head in ((good, 0, "OK"), (bad, 1, "ERROR")):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = vs.main([str(path)])
                self.assertEqual(rc, rc_want)
                self.assertTrue(buf.getvalue().startswith(head), buf.getvalue())
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(vs.main([str(Path(d) / "missing.json")]), 2)

    def test_role_and_permissions_are_optional_keys(self):
        doc = copy.deepcopy(GOOD)
        doc["scenarios"][0].update(role="admin", permissions={"PERM_USER_INVITE": True, "PERM_ROOT": False})
        self.assertEqual(vs.validate(doc), ([], []))
        for bad in ([], {}, ["PERM_A"], {"PERM_A": "yes"}, {"PERM A": True}):
            doc["scenarios"][0]["permissions"] = bad
            self.assertTrue(any("permissions: must be a non-empty object" in e for e in errors(doc)), bad)
        doc["scenarios"][0]["permissions"] = {"PERM_A": True}
        doc["scenarios"][0]["role"] = ""
        self.assertIn("$.scenarios[0] (S1).role: must be a non-empty string", errors(doc))

    def context(self, project, servers, doc, cache=None):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            (proj / ".test-browser").mkdir(parents=True)
            (proj / ".test-browser" / "project.toml").write_text(project)
            for (server, actor), perms in (cache or {}).items():
                f = proj / ".test-browser" / ".temp" / "identity" / f"{server}.{actor}.json"
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps({"permissions": perms, "read_at": "2026-12-10T10:00:00Z"}))
            cfg = Path(d) / "cfg" / "demo"
            cfg.mkdir(parents=True)
            (cfg / "servers.toml").write_text(servers)
            old_cwd, old_env = os.getcwd(), os.environ.get("TEST_BROWSER_CONFIG_HOME")
            os.chdir(proj)
            os.environ["TEST_BROWSER_CONFIG_HOME"] = str(Path(d) / "cfg")
            try:
                return vs.context_warnings(doc)
            finally:
                os.chdir(old_cwd)
                if old_env is None:
                    os.environ.pop("TEST_BROWSER_CONFIG_HOME", None)
                else:
                    os.environ["TEST_BROWSER_CONFIG_HOME"] = old_env

    def test_context_checks_live_permissions(self):
        project = 'id = "demo"\n[identity]\nsource = "/userinfo/"\npermissions = "permissions"\n'
        servers = '[dev1]\norigin = "https://d1.test"\n[dev1.actors]\nadmin = "agent admin"\nuser = "agent user"\n'
        doc = copy.deepcopy(GOOD)
        del doc["scenarios"][1]
        doc["scenarios"][0].update(role="admin", permissions={"PERM_USER_INVITE": True, "PERM_ROOT": False})
        warns = self.context(project, servers, doc, {("dev1", "admin"): ["PERM_USER_INVITE"]})
        self.assertEqual(warns, [])
        warns = self.context(project, servers, doc, {("dev1", "admin"): ["PERM_ROOT"]})
        self.assertEqual(len(warns), 1, warns)
        self.assertIn("S1: actor 'admin' on dev1 does not cover the scenario live "
                      "(PERM_ROOT present, PERM_USER_INVITE missing", warns[0])
        warns = self.context(project, servers, doc)
        self.assertTrue(warns[0].startswith("S1: no live permissions cached for dev1.admin"), warns)
        self.assertIn("login.py demo-dev1-admin", warns[0])
        # no [identity] in the project → no permission check
        self.assertEqual(self.context('id = "demo"\n', servers, doc), [])

    def test_context_checks_servers_and_actors(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            (proj / ".test-browser").mkdir(parents=True)
            (proj / ".test-browser" / "project.toml").write_text('id = "demo"\n')
            cfg = Path(d) / "cfg" / "demo"
            cfg.mkdir(parents=True)
            (cfg / "servers.toml").write_text('[dev1]\norigin = "https://d1.test"\n[dev1.actors]\nuser = "viewer"\n')
            old_cwd, old_env = os.getcwd(), os.environ.get("TEST_BROWSER_CONFIG_HOME")
            os.chdir(proj)
            os.environ["TEST_BROWSER_CONFIG_HOME"] = str(Path(d) / "cfg")
            try:
                warns = vs.context_warnings(GOOD)
            finally:
                os.chdir(old_cwd)
                if old_env is None:
                    os.environ.pop("TEST_BROWSER_CONFIG_HOME", None)
                else:
                    os.environ["TEST_BROWSER_CONFIG_HOME"] = old_env
        self.assertTrue(any("S1: actor 'admin' is not listed under [dev1.actors]" in w for w in warns), warns)
        self.assertTrue(any(w.startswith("S2: NO_SERVER") for w in warns), warns)


if __name__ == "__main__":
    unittest.main()
