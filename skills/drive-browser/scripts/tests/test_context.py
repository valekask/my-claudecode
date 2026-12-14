import io
import json
import unittest
from contextlib import redirect_stdout

from helpers import EnvPatch, make_project, tmpdir

import tbcontext as tbc

PROJECT = """
    id = "demo"
    [apps.platform]
    map = "app-map.md"
    match = "/"
    [apps.dashboard]
    map = "app-map-dashboard.md"
    match = "/ca2/"
    [login]
    start = "/workspaces"
    ready = 'role=button[name="User menu"]'
    [local]
    serve = "npx nx serve demo --port {port}"
"""
SERVERS = """
    [dev1]
    origin = "https://dev1.example.test"
    writes = true
    [dev1.actors]
    admin = "platform admin"
    [dev3]
    origin = "https://dev3.example.test/"
    login = "manual"
"""


class ContextTest(unittest.TestCase):
    def test_project_mode_reads_project_and_servers(self):
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT, SERVERS, extra={"app-map-dashboard.md": "# d\n"})
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                ctx = tbc.context(proj, target="dev1",
                                  url="https://dev1.example.test/ca2/#/o/w/d")
        self.assertEqual(ctx["mode"], "project")
        self.assertEqual(ctx["id"], "demo")
        self.assertEqual(ctx["target"]["name"], "dev1")
        self.assertTrue(ctx["target"]["writes"])
        self.assertEqual(ctx["target"]["actors"], {"admin": "platform admin"})
        self.assertEqual(ctx["app"]["name"], "dashboard")
        self.assertEqual(ctx["login"]["start"], "/workspaces")
        self.assertEqual(ctx["warnings"], [])

    def test_walks_up_from_a_subdir(self):
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT, SERVERS)
            sub = proj / "a" / "b"
            sub.mkdir(parents=True)
            self.assertEqual(tbc.find_tb_dir(sub), (proj / ".test-browser").resolve())

    def test_url_target_matches_origin_and_trailing_slash_is_dropped(self):
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT, SERVERS)
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                ctx = tbc.context(proj, target="https://dev3.example.test/workspaces")
        self.assertEqual(ctx["target"]["name"], "dev3")
        self.assertEqual(ctx["target"]["origin"], "https://dev3.example.test")
        self.assertEqual(ctx["target"]["login"], "manual")

    def test_unknown_target_is_no_server_with_fix(self):
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT, SERVERS)
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                with self.assertRaises(tbc.ContextError) as e:
                    tbc.context(proj, target="dev9")
        self.assertEqual(e.exception.code, "NO_SERVER")
        self.assertIn("[dev9]", e.exception.fix)
        self.assertIn("known: dev1, dev3", e.exception.message)

    def test_missing_servers_file_is_no_server(self):
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT)
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                with self.assertRaises(tbc.ContextError) as e:
                    tbc.context(proj)
        self.assertEqual(e.exception.code, "NO_SERVER")
        self.assertIn("servers.toml", e.exception.fix)

    def test_no_test_browser_dir_is_no_project(self):
        with tmpdir() as d:
            with self.assertRaises(tbc.ContextError) as e:
                tbc.context(d)
        self.assertEqual(e.exception.code, "NO_PROJECT")

    def test_legacy_env_local_fallback(self):
        with tmpdir() as d:
            proj, _ = make_project(d, None, extra={".env.local": "TEST_BROWSER_USERNAME=x\n"})
            ctx = tbc.context(proj)
        self.assertEqual(ctx["mode"], "legacy")
        self.assertTrue(ctx["env_file"].endswith(".test-browser/.env.local"))

    def test_bad_id_and_bad_login_mode_are_bad_config(self):
        with tmpdir() as d:
            proj, cfg = make_project(d, 'id = "Bad Id"\n', SERVERS)
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                with self.assertRaises(tbc.ContextError) as e:
                    tbc.context(proj)
        self.assertEqual(e.exception.code, "BAD_CONFIG")
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT, '[x]\norigin = "https://x.test"\nlogin = "sso"\n')
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                with self.assertRaises(tbc.ContextError) as e:
                    tbc.context(proj)
        self.assertEqual(e.exception.code, "BAD_CONFIG")

    def test_writes_must_be_a_boolean(self):
        # F5: writes = "false" was True through bool()
        for val in ('"false"', '"true"', "1", "0"):
            with tmpdir() as d:
                proj, cfg = make_project(d, PROJECT, f'[dev1]\norigin = "https://d1.test"\nwrites = {val}\n')
                with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                    with self.assertRaises(tbc.ContextError, msg=val) as e:
                        tbc.context(proj, target="dev1")
            self.assertEqual(e.exception.code, "BAD_CONFIG")
            self.assertIn("writes", e.exception.message)
            self.assertIn("[dev1] writes = true", e.exception.fix)
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT, '[dev1]\norigin = "https://d1.test"\n')
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                self.assertIs(tbc.context(proj, target="dev1")["target"]["writes"], False)

    def test_malformed_tables_are_bad_config_not_a_traceback(self):
        # F24
        cases = {'login = "manual"\n': "[login]",
                 'profiles = ["a"]\n': "[profiles]",
                 'local = "npx serve"\n': "[local]",
                 '[login]\nstart = 1\n': "`start`",
                 '[profiles]\nsource = 5\n': "`source`",
                 '[apps.x]\nmap = "app-map.md"\nmatch = 1\n': "`match`"}
        for body, want in cases.items():
            with tmpdir() as d:
                proj, cfg = make_project(d, 'id = "demo"\n' + body, SERVERS)
                with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                    with self.assertRaises(tbc.ContextError, msg=body) as e:
                        tbc.context(proj)
            self.assertEqual(e.exception.code, "BAD_CONFIG", body)
            self.assertIn(want, e.exception.message, body)
            self.assertTrue(e.exception.fix)
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT, '[dev1]\norigin = "https://d1.test"\nactors = "admin"\n')
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                with self.assertRaises(tbc.ContextError) as e:
                    tbc.context(proj)
        self.assertEqual(e.exception.code, "BAD_CONFIG")
        self.assertIn("[dev1.actors]", e.exception.message)
        with tmpdir() as d:  # the CLI prints the stop, no traceback
            proj, cfg = make_project(d, 'id = "demo"\nlogin = "manual"\n', SERVERS)
            buf = io.StringIO()
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg), redirect_stdout(buf):
                rc = tbc.main(["--dir", str(proj)])
        self.assertEqual((rc, json.loads(buf.getvalue())["status"]), (2, "BAD_CONFIG"))

    def test_unknown_keys_are_warnings(self):
        with tmpdir() as d:
            proj, cfg = make_project(d, 'colour = "red"\n' + PROJECT,
                                     SERVERS + '[dev4]\norigin = "https://d4.test"\npassword = "nope"\n')
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                ctx = tbc.context(proj)
        self.assertIn("project.toml: unknown key 'colour'", ctx["warnings"])
        self.assertIn("servers.toml [dev4]: unknown key 'password'", ctx["warnings"])
        self.assertNotIn("password", json.dumps(ctx["servers"]))

    IDENTITY = ('[identity]\nsource = "/userinfo/"\npermissions = "permissions"\nlogin = "username"\n'
                'roles_source = "/rest/settings/application/{login}"\nroles = "roles"\n')

    def test_identity_section_is_known_and_has_defaults(self):
        # regression: fna-ui got "unknown key 'identity'"
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT + self.IDENTITY, SERVERS)
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                ctx = tbc.context(proj, target="dev1")
        self.assertFalse([w for w in ctx["warnings"] if "identity" in w], ctx["warnings"])
        self.assertEqual(ctx["identity"], {"source": "/userinfo/", "permissions": "permissions", "login": "username",
                                           "roles_source": "/rest/settings/application/{login}", "roles": "roles",
                                           "auth": "auto", "token": "localStorage.access_token"})
        self.assertEqual(ctx["target"]["identity"], {})  # nothing cached yet

    def test_identity_bad_config(self):
        cases = {'source = "userinfo"\npermissions = "p"\n': "`source`",
                 'source = "/u"\n': "`permissions`",
                 'source = "/u"\npermissions = "p"\nroles_source = "/r"\n': "needs `roles`",
                 'source = "/u"\npermissions = "p"\nroles_source = "/r/{login}"\nroles = "r"\n': "`login` is not set",
                 'source = "/u"\npermissions = "p"\nauth = "basic"\n': "`auth`",
                 'source = "/u"\npermissions = "p"\ntoken = "cookie.x"\n': "`token`"}
        for body, want in cases.items():
            with tmpdir() as d:
                proj, cfg = make_project(d, PROJECT + "[identity]\n" + body, SERVERS)
                with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                    with self.assertRaises(tbc.ContextError, msg=body) as e:
                        tbc.context(proj)
            self.assertEqual(e.exception.code, "BAD_CONFIG")
            self.assertIn(want, e.exception.message)
            self.assertTrue(e.exception.fix)

    def test_identity_unknown_key_is_a_warning(self):
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT + '[identity]\nsource = "/u"\npermissions = "p"\nfield = "x"\n', SERVERS)
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                ctx = tbc.context(proj)
        self.assertIn("project.toml [identity]: unknown key 'field'", ctx["warnings"])

    def test_cached_identity_shows_on_the_target(self):
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT + self.IDENTITY, SERVERS)
            tb = proj / ".test-browser"
            tbc.write_cached_identity(tb, "dev1", "admin", {"permissions": ["PERM_A"], "roles": ["R"]}, "2026-12-10T10:00:00Z")
            tbc.write_cached_identity(tb, "dev1", "user", {"permissions": []}, "2026-12-10T10:00:00Z")  # not in actors
            tbc.write_cached_identity(tb, "dev3", "admin", {"permissions": ["PERM_Z"]}, "2026-12-10T10:00:00Z")
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                ctx = tbc.context(proj, target="dev1")
        self.assertEqual(ctx["target"]["identity"], {
            "admin": {"permissions": ["PERM_A"], "roles": ["R"], "read_at": "2026-12-10T10:00:00Z"},
            "user": {"permissions": [], "read_at": "2026-12-10T10:00:00Z"}})

    def test_no_identity_section_means_no_identity_key(self):
        with tmpdir() as d:
            proj, cfg = make_project(d, PROJECT, SERVERS)
            with EnvPatch(TEST_BROWSER_CONFIG_HOME=cfg):
                ctx = tbc.context(proj, target="dev1")
        self.assertIsNone(ctx["identity"])
        self.assertNotIn("identity", ctx["target"])

    def test_cli_prints_json_and_exit_2_on_stop(self):
        with tmpdir() as d:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = tbc.main(["--dir", d])
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(buf.getvalue())["status"], "NO_PROJECT")


if __name__ == "__main__":
    unittest.main()
