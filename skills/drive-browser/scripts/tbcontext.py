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

CLI (prints one JSON object, no secrets):
  tbcontext.py                      the project: dir, id, apps, login, local, profiles, servers
  tbcontext.py --target dev1        + the resolved target (name, origin, writes, login, actors)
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
PROJECT_KEYS = {"id", "apps", "profiles", "login", "local"}
LOGIN_KEYS = {"start", "ready", "user", "pass", "submit"}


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
        if not (tb_dir / app["map"]).is_file():
            warnings.append(f"[apps.{name}] map file not found: {app['map']}")
    login = data.get("login") or {}
    warnings += [f"project.toml [login]: unknown key '{k}'" for k in login if k not in LOGIN_KEYS]
    return {
        "id": pid,
        "apps": {n: {"map": a["map"], "match": a.get("match", "/")} for n, a in apps.items()},
        "profiles": data.get("profiles") or None,
        "login": {k: login.get(k) for k in LOGIN_KEYS},
        "local": data.get("local") or None,
        "_warnings": warnings,
    }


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
        servers[name] = {
            "origin": origin.rstrip("/"),
            "writes": bool(s.get("writes", False)),
            "login": login,
            "actors": dict(s.get("actors") or {}),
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
        "test_data": "test-data.md" if (tb / "test-data.md").is_file() else None,
        "servers": {n: {k: v for k, v in s.items() if not k.startswith("_")} for n, s in servers.items()},
        "warnings": project["_warnings"] + [f"servers.toml [{n}]: unknown key '{k}'"
                                            for n, s in servers.items() for k in s["_unknown"]],
    }
    if target:
        name, s = resolve_target(servers, target, project["id"])
        out["target"] = {"name": name, **{k: v for k, v in s.items() if not k.startswith("_")}}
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
