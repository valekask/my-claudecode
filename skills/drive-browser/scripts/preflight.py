#!/usr/bin/env python3
"""Preflight (D15): stop early, with one fix line (D9), when a run cannot work.

  preflight.py --url <url> [--actors admin,user] [--json]
  preflight.py --list [--json]                  hosts + actors in credentials.toml (never a login or a password)

Checks, in order — the first failure stops:
  BAD_CONFIG    --url is not a full http(s) URL, or credentials.toml is not valid
  NO_CREDS      an actor has no account for the URL's host (asked of login.py's reader; no value is printed)
  UNREACHABLE   the URL gives no HTTP answer (any HTTP status counts as an answer)
A server where a person logs in (manual) needs no --actors. Profiles, permissions and the server list are
the agent's to read (project.md, the server list the project's .test-browser/README.md points to).

Prints `OK host=… actors=…` or `<CODE>  <message>` + `fix: …`; --json prints {"status", "message", "fix",
"host", "actors"}. Exit 0 on OK, 2 on a stop.
"""

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import login  # noqa: E402  (the only reader of credentials.toml)

HTTP_TIMEOUT = 10
Stop = login.Stop


def http_get(url, timeout=HTTP_TIMEOUT):
    """→ HTTP status. Any HTTP status is an answer; network errors raise OSError."""
    req = urllib.request.Request(url, headers={"User-Agent": "test-browser-preflight", "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        e.close()
        return e.code


def preflight(url, actors=()):
    if not login.origin(url):
        raise Stop("BAD_CONFIG", f"--url must be a full http(s) URL: {url!r}",
                   "pass the server's URL from the server list, for example --url https://host/")
    for actor in actors:
        login.find_account(url, actor)  # values are read and dropped here, never printed
    try:
        http_get(url)
    except (OSError, ValueError) as e:
        raise Stop("UNREACHABLE", f"{login.origin(url)} does not answer: {getattr(e, 'reason', e)}",
                   "check that the server is up and reachable from this machine (VPN?); for a local serve, "
                   "start it as the project's docs say")
    return {"status": "OK", "message": None, "fix": None, "host": urlsplit(url).hostname, "actors": list(actors)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--url", help="the server URL the run uses")
    g.add_argument("--list", action="store_true", help="print the hosts and actors of credentials.toml")
    ap.add_argument("--actors", default="", help="comma list of actors the run logs in as")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.list:
            path, accounts = login.list_accounts()
            if a.json:
                print(json.dumps({"file": str(path) if path else None,
                                  "accounts": [{"host": h, "actor": x} for h, x in accounts]}, indent=2))
            else:
                print(f"file: {path or 'none (no credentials.toml here or in the main working tree)'}")
                for h, x in accounts:
                    print(f"{h}  {x}")
            return 0
        rec = preflight(a.url, [x.strip() for x in a.actors.split(",") if x.strip()])
    except Stop as e:
        rec = {"status": e.code, "message": e.message, "fix": e.fix}
    if a.json:
        print(json.dumps(rec, indent=2))
    elif rec["status"] == "OK":
        print(f"OK  host={rec['host']} actors={','.join(rec['actors']) or '-'}")
    else:
        print(f"{rec['status']}  {rec['message']}")
        print(f"fix: {rec['fix']}")
    return 0 if rec["status"] == "OK" else 2


if __name__ == "__main__":
    sys.exit(main())
