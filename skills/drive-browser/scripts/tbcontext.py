#!/usr/bin/env python3
"""Project context for browser testing — find `.test-browser/`, read project.toml and servers.toml.

Three layers of facts (no secrets here):

  project   <repo>/.test-browser/project.toml                     committed, read by scripts
  external  ~/.config/test-browser/<id>/servers.toml              server list, actors (no secrets)
  personal  ~/.config/test-browser/<id>/credentials.toml          read ONLY by login.py — never here

Legacy (no project.toml): `.test-browser/.env.local` (one user per project), found by this chain:
  1. <the .test-browser/ found>/.env.local
  2. the main working tree's .test-browser/.env.local   (a worktree does not carry the ignored file)
This module reports only WHERE the legacy file is. login.py reads its values.

Identity (D37): project.toml [identity] says where the account's live permissions are read after a
login (source = an endpoint such as /userinfo, permissions = the field with the list; optional
roles_source + roles for the role names, login = the field that fills {login}; auth/token when the
API needs the page's bearer token). login.py reads them through the logged-in session and caches them per server + actor in
<.test-browser>/.temp/identity/<server>.<actor>.json; `--target` shows the cached ones (no browser).

CLI (prints one JSON object, no secrets):
  tbcontext.py                      the project: dir, id, apps, login, local, profiles, servers
  tbcontext.py --target dev1        + the resolved target (name, origin, writes, login, actors,
                                      identity: the cached live permissions per actor)
  tbcontext.py --url <url>          + the app whose `match` fits the URL (its app-map)
Exit 0, or 2 with {"status": <CODE>, "message", "fix"} when the context is missing or wrong.

Env overrides (tests, unusual setups): TEST_BROWSER_CONFIG_HOME (default ~/.config/test-browser).
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

TB_DIR = ".test-browser"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
SERVER_KEYS = {"origin", "writes", "login", "actors"}
PROJECT_KEYS = {"id", "apps", "profiles", "login", "local", "identity"}
LOGIN_KEYS = {"start", "ready", "user", "pass", "submit"}
IDENTITY_KEYS = {"source", "permissions", "login", "roles_source", "roles", "auth", "token"}


class ContextError(Exception):
    """A stop with one fix line (D9). `code` is a stable reason code."""

    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.message, self.fix = code, message, fix

    def as_dict(self):
        return {"status": self.code, "message": self.message, "fix": self.fix}


# ---------------------------------------------------------------- locations


def config_home():
    return Path(os.environ.get("TEST_BROWSER_CONFIG_HOME") or Path.home() / ".config" / "test-browser")


def user_dir(project_id):
    return config_home() / project_id


def git_toplevel(start):
    try:
        out = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


def find_tb_dir(start=None):
    """Walk up from `start` to the git top-level (or the filesystem root) for `.test-browser/`."""
    here = Path(start or os.getcwd()).resolve()
    top = git_toplevel(here)
    for d in [here, *here.parents]:
        if (d / TB_DIR).is_dir():
            return d / TB_DIR
        if top and d == top:
            break
    return None


def main_worktree(start):
    """The main working tree of the repo that holds `start` (first entry of `git worktree list`)."""
    try:
        out = subprocess.run(["git", "-C", str(start), "worktree", "list", "--porcelain"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in out.stdout.splitlines():
        if line.startswith("worktree "):
            return Path(line[len("worktree "):])
    return None


def legacy_env_file(tb_dir):
    """The legacy `.env.local` by the chain in the module doc, or None."""
    own = tb_dir / ".env.local"
    if own.is_file():
        return own
    main = main_worktree(tb_dir.parent)
    if main:
        cand = main / TB_DIR / ".env.local"
        if cand.is_file():
            return cand
    return None


# ---------------------------------------------------------------- readers


def read_toml(path, what):
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ContextError("BAD_CONFIG", f"{what} is not valid TOML: {path}: {e}",
                           f"fix the TOML syntax in {path}")


def load_project(tb_dir):
    """project.toml → dict with defaults filled in, plus `_warnings`."""
    path = tb_dir / "project.toml"
    data = read_toml(path, "project.toml")
    warnings = [f"project.toml: unknown key '{k}'" for k in data if k not in PROJECT_KEYS]
    pid = data.get("id")
    if not isinstance(pid, str) or not ID_RE.match(pid):
        raise ContextError("BAD_CONFIG", f"project.toml has no valid `id` (lowercase, digits, . _ -): {path}",
                           f'add `id = "<project>"` to {path}')
    apps = data.get("apps") or {}
    if not isinstance(apps, dict):
        raise ContextError("BAD_CONFIG", "project.toml [apps] must be a table of [apps.<name>]",
                           f"fix [apps] in {path}")
    for name, app in apps.items():
        if not isinstance(app, dict) or not isinstance(app.get("map"), str):
            raise ContextError("BAD_CONFIG", f"project.toml [apps.{name}] needs `map = \"<app-map file>\"`",
                               f"fix [apps.{name}] in {path}")
        if not isinstance(app.get("match", "/"), str):
            raise ContextError("BAD_CONFIG", f"project.toml [apps.{name}] `match` must be a string (\"/ca2/\")",
                               f"fix [apps.{name}] match in {path}")
        if not (tb_dir / app["map"]).is_file():
            warnings.append(f"[apps.{name}] map file not found: {app['map']}")
    login = table(data, "login", path, str)
    warnings += [f"project.toml [login]: unknown key '{k}'" for k in login if k not in LOGIN_KEYS]
    profiles = table(data, "profiles", path, str)
    local = table(data, "local", path, str)
    identity = load_identity_config(data.get("identity"), path, warnings)
    return {
        "id": pid,
        "apps": {n: {"map": a["map"], "match": a.get("match", "/")} for n, a in apps.items()},
        "profiles": profiles or None,
        "login": {k: login.get(k) for k in LOGIN_KEYS},
        "local": local or None,
        "identity": identity,
        "_warnings": warnings,
    }


def table(data, key, path, value_type=None, label=None):
    """data[key] as a table ({} when absent); every value a `value_type` when given. Else BAD_CONFIG.
    `label` is the table name in messages (default: key)."""
    label = label or key
    sec = data.get(key)
    if sec is None:
        return {}
    if not isinstance(sec, dict):
        raise ContextError("BAD_CONFIG", f"{path.name} [{label}] must be a table, not a {type(sec).__name__}",
                           f"make [{label}] a table in {path}")
    if value_type:
        for k, v in sec.items():
            if not isinstance(v, value_type):
                raise ContextError("BAD_CONFIG", f"{path.name} [{label}] `{k}` must be a string",
                                   f'set [{label}] {k} = "…" in {path}')
    return sec


def load_identity_config(sec, path, warnings):
    """project.toml [identity] → dict or None. The project names the endpoints and the field paths
    (dotted, e.g. "realm_access.roles"); the skill holds no project facts.

      source        endpoint with the permissions ("/userinfo")                      required
      permissions   field path of the permissions list in that answer                required
      login         field path of the account's login name (fills {login})            optional
      roles_source  endpoint with the role names, may hold {login}                    optional (default: source)
      roles         field path of the role list (in roles_source, else in source)     optional
      auth          "auto" (default: plain fetch, bearer token on 401/403) | "cookie" | "bearer"
      token         where the page keeps the bearer token: localStorage.<key> | sessionStorage.<key>
                    (default localStorage.access_token); read inside the page, never printed
    """
    if sec is None:
        return None
    fix_in = f"fix [identity] in {path}"
    if not isinstance(sec, dict):
        raise ContextError("BAD_CONFIG", "project.toml [identity] must be a table", fix_in)

    def endpoint(key, required):
        v = sec.get(key)
        if v is None and not required:
            return None
        if not isinstance(v, str) or not re.match(r"^(/|https?://)", v):
            raise ContextError("BAD_CONFIG", f"project.toml [identity] `{key}` must be an endpoint path (\"/userinfo\")",
                               f'set [identity] {key} = "/…" in {path}')
        return v

    def fieldpath(key, required):
        v = sec.get(key)
        if v is None and not required:
            return None
        if not isinstance(v, str) or not v.strip():
            raise ContextError("BAD_CONFIG", f"project.toml [identity] `{key}` must be a field path (dotted)",
                               f'set [identity] {key} = "<field>" in {path}')
        return v.strip()

    cfg = {"source": endpoint("source", True), "permissions": fieldpath("permissions", True),
           "login": fieldpath("login", False), "roles_source": endpoint("roles_source", False),
           "roles": fieldpath("roles", False), "auth": sec.get("auth", "auto"),
           "token": sec.get("token", "localStorage.access_token")}
    if cfg["auth"] not in ("auto", "cookie", "bearer"):
        raise ContextError("BAD_CONFIG", 'project.toml [identity] `auth` must be "auto", "cookie" or "bearer"', fix_in)
    if not isinstance(cfg["token"], str) or not re.match(r"^(localStorage|sessionStorage)\.\S+$", cfg["token"]):
        raise ContextError("BAD_CONFIG", "project.toml [identity] `token` must be localStorage.<key> or sessionStorage.<key>",
                           fix_in)
    if cfg["roles_source"] and not cfg["roles"]:
        raise ContextError("BAD_CONFIG", "project.toml [identity] `roles_source` needs `roles` (the field path)",
                           f'set [identity] roles = "roles" in {path}')
    if "{login}" in (cfg["roles_source"] or "") and not cfg["login"]:
        raise ContextError("BAD_CONFIG", "project.toml [identity] `roles_source` uses {login}, but `login` is not set",
                           f'set [identity] login = "<field with the login name in {cfg["source"]}>" in {path}')
    warnings += [f"project.toml [identity]: unknown key '{k}'" for k in sec if k not in IDENTITY_KEYS]
    return cfg


# ---------------------------------------------------------------- identity cache (D37)


def identity_cache_path(tb_dir, server, actor):
    return Path(tb_dir) / ".temp" / "identity" / f"{server}.{actor}.json"


def read_cached_identity(tb_dir, server, actor):
    """The last live identity login.py read for server + actor, or None."""
    try:
        data = json.loads(identity_cache_path(tb_dir, server, actor).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("permissions"), list):
        return None
    out = {"permissions": data["permissions"]}
    if isinstance(data.get("roles"), list):
        out["roles"] = data["roles"]
    out["read_at"] = data.get("read_at")
    return out


def write_cached_identity(tb_dir, server, actor, identity, read_at):
    path = identity_cache_path(tb_dir, server, actor)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"server": server, "actor": actor, "read_at": read_at, **identity}
    path.write_text(json.dumps(rec, indent=1) + "\n")
    return path


def load_servers(project_id):
    """servers.toml → {name: {origin, writes, login, actors}}. Missing file → ContextError NO_SERVER."""
    path = user_dir(project_id) / "servers.toml"
    if not path.is_file():
        raise ContextError("NO_SERVER", f"no server list: {path} does not exist",
                           f'create {path} with a table per server, e.g. [dev1] origin = "https://…"')
    data = read_toml(path, "servers.toml")
    servers = {}
    for name, s in data.items():
        if not isinstance(s, dict):
            continue
        origin = s.get("origin")
        if not isinstance(origin, str) or not re.match(r"^https?://[^/]+$", origin.rstrip("/")):
            raise ContextError("BAD_CONFIG", f"servers.toml [{name}] needs `origin = \"https://host[:port]\"`",
                               f"fix [{name}] origin in {path}")
        login = s.get("login", "form")
        if login not in ("form", "manual"):
            raise ContextError("BAD_CONFIG", f"servers.toml [{name}] login must be \"form\" or \"manual\"",
                               f"fix [{name}] login in {path}")
        writes = s.get("writes", False)
        if not isinstance(writes, bool):
            raise ContextError("BAD_CONFIG", f"servers.toml [{name}] writes must be true or false (a TOML boolean, "
                                             f"no quotes), got {writes!r}",
                               f"set [{name}] writes = true or writes = false in {path}")
        actors = table(s, "actors", path, str, label=f"{name}.actors")
        servers[name] = {
            "origin": origin.rstrip("/"),
            "writes": writes,
            "login": login,
            "actors": dict(actors),
            "_unknown": sorted(k for k in s if k not in SERVER_KEYS),
        }
    return servers


def origin_of(url):
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}" if p.scheme and p.netloc else ""


def resolve_target(servers, target, project_id):
    """A server name or a URL → (name, server dict). A URL matches a server by its origin."""
    if target in servers:
        return target, servers[target]
    org = origin_of(target)
    if org:
        for name, s in servers.items():
            if s["origin"] == org:
                return name, s
        raise ContextError("NO_SERVER", f"no server in servers.toml has the origin {org}",
                           f'add [<name>] origin = "{org}" to {user_dir(project_id) / "servers.toml"}')
    known = ", ".join(sorted(servers)) or "none"
    raise ContextError("NO_SERVER", f"no server '{target}' in servers.toml (known: {known})",
                       f'add [{target}] origin = "https://…" to {user_dir(project_id) / "servers.toml"}')


def app_for_url(project, url):
    """The app whose `match` is the longest prefix of the URL path (hash routes count as path)."""
    p = urlsplit(url)
    path = (p.path or "/") + (("#" + p.fragment) if p.fragment else "")
    best = None
    for name, app in project["apps"].items():
        m = app.get("match") or "/"
        if path.startswith(m) and (best is None or len(m) > len(best[1]["match"])):
            best = (name, app)
    return best


def context(start=None, target=None, url=None):
    """The full non-secret context as one dict. Raises ContextError on a stop."""
    tb = find_tb_dir(start)
    if tb is None:
        raise ContextError("NO_PROJECT", "no .test-browser/ dir between here and the repo root",
                           "scaffold .test-browser/ (drive-browser skill → Cold scaffold), or cd into the project")
    if not (tb / "project.toml").is_file():
        env = legacy_env_file(tb)
        if env is None:
            raise ContextError("NO_PROJECT", f"{tb} has no project.toml and no legacy .env.local",
                               f"add {tb / 'project.toml'} (drive-browser skill → Cold scaffold)")
        return {"mode": "legacy", "dir": str(tb), "env_file": str(env),
                "maps": sorted(p.name for p in tb.glob("app-map*.md"))}
    project = load_project(tb)
    servers = load_servers(project["id"])
    out = {
        "mode": "project",
        "dir": str(tb),
        "id": project["id"],
        "user_dir": str(user_dir(project["id"])),
        "apps": project["apps"],
        "login": {k: v for k, v in project["login"].items() if v},
        "profiles": project["profiles"],
        "local": project["local"],
        "identity": project["identity"],
        "test_data": "test-data.md" if (tb / "test-data.md").is_file() else None,
        "servers": {n: {k: v for k, v in s.items() if not k.startswith("_")} for n, s in servers.items()},
        "warnings": project["_warnings"] + [f"servers.toml [{n}]: unknown key '{k}'"
                                            for n, s in servers.items() for k in s["_unknown"]],
    }
    if target:
        name, s = resolve_target(servers, target, project["id"])
        out["target"] = {"name": name, **{k: v for k, v in s.items() if not k.startswith("_")}}
        if project["identity"]:
            cache_dir = identity_cache_path(tb, name, "x").parent
            actors = set(s["actors"]) | {f.name[len(name) + 1:-5] for f in cache_dir.glob(f"{name}.*.json")}
            cached = {a: read_cached_identity(tb, name, a) for a in sorted(actors)}
            out["target"]["identity"] = {a: v for a, v in cached.items() if v}
    if url:
        hit = app_for_url(project, url)
        out["app"] = {"name": hit[0], **hit[1]} if hit else None
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", help="server name from servers.toml, or a URL")
    ap.add_argument("--url", help="a URL; prints the app (and app-map) it belongs to")
    ap.add_argument("--dir", help="start the search here (default: the current dir)")
    a = ap.parse_args(argv)
    try:
        print(json.dumps(context(a.dir, a.target, a.url), indent=2))
        return 0
    except ContextError as e:
        print(json.dumps(e.as_dict(), indent=2))
        return 2


if __name__ == "__main__":
    sys.exit(main())
