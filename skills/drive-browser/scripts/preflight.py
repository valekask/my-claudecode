#!/usr/bin/env python3
"""Preflight (D15): stop early, with one fix line (D9), when a run cannot work.

  preflight.py --target <server|url> [--actors admin,user] [--profiles a,b] [--json]

Checks, in order — the first failure stops:
  NO_PROJECT / BAD_CONFIG  .test-browser/project.toml missing or wrong
  NO_SERVER                the target is not in ~/.config/test-browser/<id>/servers.toml
  NO_CREDS                 an actor has no [<server>.<actor>] login + password
                           (asked through `login.py --check`: only login.py reads credentials.toml)
  UNREACHABLE              the origin does not answer over HTTP (any HTTP status counts as an answer);
                           for a local server (`local`, `local-*`, or a localhost origin) the fix line is
                           project.toml [local] serve, with {port} = the origin's port
  PROFILE_MISMATCH         an expected profile (--profiles) is not live (project.toml [profiles]);
                           a subset check: extra live profiles are fine, a scenario names only
                           the profiles it depends on
  BAD_CONFIG               profiles are expected but project.toml has no [profiles] source (no way
                           to verify them)
A login = "manual" server needs no credentials. Profiles that cannot be read without a login
(HTTP 401/403, not JSON) are NOT a stop: `profiles_live` is null and a note says to read them in
the logged-in session. No identity, role or version checks (D15); login.py reads the live identity after a
login (D37), never as a stop.

Legacy project (no project.toml): only checks that the legacy .env.local is found.

Prints `OK target=… origin=…` or `<CODE> <message>` + `fix: …`; --json prints
{"status", "message", "fix", "target": {"name", "origin"}, "login", "writes", "profiles_live", "notes"}.
Exit 0 on OK, 2 on a stop.
"""

import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tbcontext as tbc  # noqa: E402

HERE = Path(__file__).resolve().parent
HTTP_TIMEOUT = 10


class Stop(Exception):
    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.message, self.fix = code, message, fix


def http_get(url, timeout=HTTP_TIMEOUT):
    """→ (status, body bytes). Any HTTP status is an answer; network errors raise OSError."""
    req = urllib.request.Request(url, headers={"User-Agent": "test-browser-preflight", "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(1_000_000)
    except urllib.error.HTTPError as e:
        e.close()
        return e.code, b""


def check_creds(target, actor, start_dir):
    cmd = [sys.executable, str(HERE / "login.py"), "preflight", "--server", target, "--actor", actor,
           "--check", "--json"]
    if start_dir:
        cmd += ["--dir", start_dir]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    try:
        rec = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise Stop("NO_CREDS", f"login.py --check gave no answer for '{actor}'", "run login.py --check by hand")
    if rec.get("status") != "OK":
        raise Stop(rec.get("status") or "NO_CREDS", rec.get("message") or "", rec.get("fix") or "")


def is_local(t):
    """A server this machine serves: named `local` or `local-*`, or an origin on localhost."""
    host = urlsplit(t["origin"]).hostname or ""
    return t["name"] == "local" or t["name"].startswith("local-") or host in ("localhost", "127.0.0.1", "::1")


def field(data, dotted):
    for part in dotted.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def preflight(target, actors=(), profiles=None, start_dir=None):
    try:
        ctx = tbc.context(start_dir, target=target)
    except tbc.ContextError as e:
        raise Stop(e.code, e.message, e.fix)
    if ctx["mode"] == "legacy":
        if profiles:
            raise Stop("BAD_CONFIG", f"the scenarios expect profiles {sorted(profiles)}, but a legacy project "
                                     "(no project.toml) has no [profiles] source to read them from",
                       "add .test-browser/project.toml with [profiles], or drop `profiles` from the scenario file")
        return {"status": "OK", "message": f"legacy project; credentials from {ctx['env_file']}", "fix": None,
                "target": {"name": target, "origin": tbc.origin_of(target) or None}, "login": "form",
                "writes": None, "profiles_live": None, "notes": ["legacy .env.local in use (one user)"]}
    t = ctx["target"]
    notes = list(ctx.get("warnings") or [])
    src = ctx.get("profiles") or {}
    if profiles and not src.get("source"):
        raise Stop("BAD_CONFIG", f"the scenarios expect profiles {sorted(profiles)}, but project.toml has no "
                                 "[profiles] source to read them from",
                   "add [profiles] source = \"/…\" (and field) to .test-browser/project.toml, "
                   "or drop `profiles` from the scenario file")
    if t["login"] != "manual":
        for actor in actors:
            check_creds(target, actor, start_dir)
    elif actors:
        notes.append("manual login: a person logs in once per session in a headed window")

    try:
        http_get(t["origin"] + "/")
    except (OSError, ValueError) as e:
        local = ctx.get("local") or {}
        if is_local(t) and local.get("serve"):
            serve = local["serve"].replace("{port}", str(urlsplit(t["origin"]).port or "{port}"))
            fix = f"start the app: {serve}" + (f" (needs {local['needs']})" if local.get("needs") else "")
        else:
            fix = f"check that {t['origin']} is up and reachable from this machine (VPN?)"
        reason = getattr(e, "reason", e)
        raise Stop("UNREACHABLE", f"{t['origin']} does not answer: {reason}", fix)

    live = None
    if profiles is not None and src.get("source"):
        try:
            status, body = http_get(t["origin"] + src["source"])
            data = json.loads(body) if status == 200 else None
        except (OSError, ValueError):
            status, data = "error", None
        val = field(data, src.get("field") or "profiles") if data is not None else None
        if isinstance(val, str):
            val = [x.strip() for x in val.split(",") if x.strip()]
        if isinstance(val, list):
            live = [str(x) for x in val]
            missing = sorted(set(profiles) - set(live))
            if missing:
                raise Stop("PROFILE_MISMATCH",
                           f"{t['name']} runs profiles {live}, the scenarios expect {sorted(profiles)} "
                           f"(missing: {missing})",
                           "pick a server with the expected profiles (--target), or fix `profiles` in the scenario file")
        else:
            notes.append(f"profiles: not readable without a login (HTTP {status}); read "
                         f"{src['source']} in the logged-in session")

    return {"status": "OK", "message": None, "fix": None,
            "target": {"name": t["name"], "origin": t["origin"]}, "login": t["login"], "writes": t["writes"],
            "profiles_live": live, "notes": notes}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", required=True, help="server name from servers.toml, or a URL")
    ap.add_argument("--actors", default="", help="comma list of actors the run logs in as")
    ap.add_argument("--profiles", help="comma list of profiles the scenarios expect")
    ap.add_argument("--dir", help="find .test-browser/ from here (default: the current dir)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    actors = [x.strip() for x in a.actors.split(",") if x.strip()]
    profiles = [x.strip() for x in a.profiles.split(",") if x.strip()] if a.profiles is not None else None
    try:
        rec = preflight(a.target, actors, profiles, a.dir)
    except Stop as e:
        rec = {"status": e.code, "message": e.message, "fix": e.fix}
    if a.json:
        print(json.dumps(rec, indent=2))
    elif rec["status"] == "OK":
        t = rec["target"]
        print(f"OK  target={t['name']} origin={t['origin']} login={rec['login']} writes={rec['writes']}")
        for n in rec.get("notes") or []:
            print(f"note: {n}")
    else:
        print(f"{rec['status']}  {rec['message']}")
        print(f"fix: {rec['fix']}")
    return 0 if rec["status"] == "OK" else 2


if __name__ == "__main__":
    sys.exit(main())
