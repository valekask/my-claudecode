#!/usr/bin/env python3
"""Smoke result json (format 1, D32): create the skeleton, derive the roll-up, validate. Stdlib only.

  result.py init <scenarios.json> --out <dir> [--target <name>] [--origin <url>]
                 [--evidence none|fail|full] [--preflight <json file | ->]
  result.py finalize <result.json> [--no-files]      counts + verdict + summary + finished, then validate
  result.py validate <result.json> [--no-files]

init writes <dir>/<base>-smoke-result.json (<base> = the scenario file name without
-smoke-scenarios.json). Every scenario starts as `blocked` / "not run"; the runner changes each one
it runs. --preflight takes a stop record {"status", "message", "fix"} (from preflight.py or
login.py --json): on a non-OK status every scenario is `blocked` with reason "preflight".
login.py codes map to the preflight codes: REFUSED → LOGIN_REFUSED, MANUAL_NEEDED → LOGIN_FAILED.

Roll-up: verdict `blocked` when preflight is not OK; else `fail` when any scenario fails; else
`blocked` when any is blocked; else `pass` (skipped and known allowed).

Identity (D37), optional keys, still format 1:
  environment.identity.<actor> = {"permissions": [..] | null, "roles"?: [..], "error"?: "…"}
                                 the live identity login.py read for the actor (null + error: not read)
  scenario "role", "permissions"  copied from the scenario file by init
  scenario "role_note"            set by the runner when the actor's live permissions differ from the
                                 usual set of the scenario's role; the status is judged by the permissions
A scenario whose `permissions` disagree with its actor's live permissions and that has no role_note
is a WARN.

validate prints `OK <file>: <summary>` or `ERROR …` lines (+ `WARN …`). Exit 0 valid, 1 invalid,
2 unreadable. Unknown top-level keys (for example `tree`) are allowed: consumers ignore them.
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

STATUSES = ("pass", "fail", "blocked", "skipped", "known")
LEVELS = ("none", "fail", "full")
PREFLIGHT_CODES = {"OK", "NO_PROJECT", "BAD_CONFIG", "NO_SERVER", "NO_CREDS", "UNREACHABLE",
                   "PROFILE_MISMATCH", "LOGIN_REFUSED", "LOGIN_FAILED"}
LOGIN_TO_PREFLIGHT = {"REFUSED": "LOGIN_REFUSED", "MANUAL_NEEDED": "LOGIN_FAILED"}
AUTH_CODES = {"REUSED", "LOGGED_IN", "REFUSED", "LOGIN_FAILED", "MANUAL_NEEDED", "UNREACHABLE",
              "NO_CREDS", "NOT_USED"}
FAILURE_KEYS = ("step", "step_text", "selector", "url", "console", "requests")
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
SENSITIVE = re.compile(r"[?&#;](code|token|access_token|id_token|refresh_token|state|session_state|"
                       r"password|passwd|pwd|secret|api_key|apikey|sid)=", re.I)
REQUIRED = ("format", "id", "scenarios_file", "verdict", "summary", "preflight", "target", "auth",
            "evidence_level", "counts", "scenarios", "declined_ac", "created", "also_noticed",
            "live_fallbacks", "videos", "started", "finished")


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def empty_failure():
    return {"step": None, "step_text": None, "selector": None, "url": None, "console": [], "requests": []}


# ---------------------------------------------------------------- roll-up


def tally(doc):
    counts = {k: 0 for k in STATUSES}
    for s in doc.get("scenarios") or []:
        if isinstance(s, dict) and s.get("status") in counts:
            counts[s["status"]] += 1
    return counts


def roll_up(doc):
    counts = tally(doc)
    if (doc.get("preflight") or {}).get("status", "OK") != "OK":
        verdict = "blocked"
    elif counts["fail"]:
        verdict = "fail"
    elif counts["blocked"]:
        verdict = "blocked"
    else:
        verdict = "pass"
    parts = [f"{counts[k]} {k}" for k in STATUSES if counts[k] or k == "pass"]
    return counts, verdict, f"{verdict} — " + ", ".join(parts)


# ---------------------------------------------------------------- init


def result_path(scenarios_path, out_dir):
    base = Path(scenarios_path).name
    base = re.sub(r"(-smoke)?-scenarios\.json$|\.json$", "", base)
    return Path(out_dir) / f"{base}-smoke-result.json"


def init(scenarios_path, out_dir, target=None, origin=None, evidence="fail", preflight=None):
    sc = json.loads(Path(scenarios_path).read_text())
    out = result_path(scenarios_path, out_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    pf = {"status": "OK", "message": None, "fix": None}
    if preflight:
        code = LOGIN_TO_PREFLIGHT.get(preflight.get("status"), preflight.get("status") or "OK")
        pf = {"status": code, "message": preflight.get("message"), "fix": preflight.get("fix")}
    stopped = pf["status"] != "OK"
    scenarios = []
    for s in sc.get("scenarios") or []:
        row = {
            "id": s["id"], "title": s["title"], "actor": s.get("actor"), "url": None,
            "covers": list(s.get("covers") or []), "status": "blocked",
            "reason": "preflight" if stopped else "not run",
            "expected": s.get("expected"), "actual": None,
            "failure": empty_failure(), "evidence": []}
        for k in ("role", "permissions"):
            if k in s:
                row[k] = s[k]
        scenarios.append(row)
    doc = {
        "format": 1,
        "id": sc.get("id"),
        "scenarios_file": os.path.relpath(Path(scenarios_path).resolve(), out.parent.resolve()),
        "verdict": "blocked",
        "summary": "",
        "preflight": pf,
        "target": {"name": target or sc.get("target"), "origin": origin},
        "environment": {"profiles": None, "profiles_expected": sc.get("profiles")},
        "auth": {},
        "evidence_level": evidence,
        "counts": {},
        "scenarios": scenarios,
        "declined_ac": sc.get("declined_ac") or [],
        "created": [],
        "also_noticed": [],
        "live_fallbacks": [],
        "videos": [],
        "started": now(),
        "finished": now() if stopped else None,
    }
    doc["counts"], doc["verdict"], doc["summary"] = roll_up(doc)
    out.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    return out, doc


# ---------------------------------------------------------------- validate


def _text(v):
    return isinstance(v, str) and v.strip() != ""


def _iso(v):
    if not isinstance(v, str):
        return False
    try:
        dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _check_url(where, url, errs):
    if url is None:
        return
    if not isinstance(url, str):
        errs.append(f"{where}: must be a string or null")
    elif SENSITIVE.search(url):
        errs.append(f"{where}: carries a secret-like query value (code=/token=/state=…); drop the query")


def _check_evidence(where, items, base, check_files, errs):
    if not isinstance(items, list):
        errs.append(f"{where}: must be a list")
        return []
    files = []
    for j, ev in enumerate(items):
        w = f"{where}[{j}]"
        if not isinstance(ev, dict) or not _text(ev.get("file")):
            errs.append(f"{w}: must be an object with `file`")
            continue
        f = ev["file"]
        if f.startswith("/") or ".." in Path(f).parts:
            errs.append(f"{w}.file: must be relative to the result file, inside its dir")
        elif check_files and not (base / f).is_file():
            errs.append(f"{w}.file: not found: {f}")
        reg = ev.get("region")
        if reg is not None:
            if not isinstance(reg, dict):
                errs.append(f"{w}.region: must be an object {{selector, box}}")
            else:
                box = reg.get("box")
                if box is not None and not (isinstance(box, list) and len(box) == 4
                                            and all(isinstance(x, (int, float)) and x >= 0 for x in box)):
                    errs.append(f"{w}.region.box: must be null or [x, y, w, h] in image pixels")
        if "caption" in ev and not isinstance(ev["caption"], str):
            errs.append(f"{w}.caption: must be a string")
        files.append(f)
    return files


def _check_failure(where, f, errs):
    if not isinstance(f, dict):
        errs.append(f"{where}: missing — every fail / blocked scenario has a failure object")
        return
    for k in FAILURE_KEYS:
        if k not in f:
            errs.append(f"{where}.{k}: missing (use null or [])")
    if f.get("step") is not None and not isinstance(f["step"], int):
        errs.append(f"{where}.step: must be a step number or null")
    _check_url(f"{where}.url", f.get("url"), errs)
    con = f.get("console", [])
    if not isinstance(con, list):
        errs.append(f"{where}.console: must be a list")
    else:
        if len(con) > 5:
            errs.append(f"{where}.console: max 5 entries, got {len(con)}")
        for i, line in enumerate(con):
            if not isinstance(line, str) or len(line) > 300:
                errs.append(f"{where}.console[{i}]: must be a string of max 300 chars")
    req = f.get("requests", [])
    if not isinstance(req, list):
        errs.append(f"{where}.requests: must be a list")
        return
    if len(req) > 10:
        errs.append(f"{where}.requests: max 10 entries, got {len(req)}")
    for i, r in enumerate(req):
        w = f"{where}.requests[{i}]"
        if not isinstance(r, dict):
            errs.append(f"{w}: must be an object")
            continue
        extra = set(r) - {"method", "path", "status", "count"}
        if extra:
            errs.append(f"{w}: only method, path, status, count are allowed (no headers or bodies): {sorted(extra)}")
        p = r.get("path")
        if not _text(p) or "?" in p or "#" in p:
            errs.append(f"{w}.path: the path only, without a query string")
        st = r.get("status")
        if st is not None and not (isinstance(st, int) and (st >= 400 or st == 0)) and st != "error":
            errs.append(f"{w}.status: only failed requests (>= 400, 0, \"error\" or null)")
        if "count" in r and not (isinstance(r["count"], int) and r["count"] >= 1):
            errs.append(f"{w}.count: must be a positive integer")


def _check_identity(ident, errs):
    """environment.identity → {actor: set(permissions)} of the readable ones."""
    if ident is None:
        return {}
    if not isinstance(ident, dict):
        errs.append("$.environment.identity: must be an object actor → {permissions, roles?}")
        return {}
    live = {}
    for actor, rec in ident.items():
        w = f"$.environment.identity.{actor}"
        if not isinstance(rec, dict):
            errs.append(f"{w}: must be {{permissions, roles?, error?}}")
            continue
        extra = set(rec) - {"permissions", "roles", "error"}
        if extra:
            errs.append(f"{w}: only permissions, roles, error are allowed: {sorted(extra)}")
        perms = rec.get("permissions")
        if perms is None:
            if not _text(rec.get("error")):
                errs.append(f"{w}: permissions null needs an error (why it was not read)")
        elif not (isinstance(perms, list) and all(_text(x) for x in perms)):
            errs.append(f"{w}.permissions: must be a list of strings or null")
        else:
            live[actor] = set(perms)
        if "roles" in rec and not (isinstance(rec["roles"], list) and all(_text(x) for x in rec["roles"])):
            errs.append(f"{w}.roles: must be a list of strings")
        if "error" in rec and not _text(rec["error"]):
            errs.append(f"{w}.error: must be a non-empty string")
    return live


def _check_role(w, s, identity, errs, warns):
    if "role" in s and not _text(s["role"]):
        errs.append(f"{w}.role: must be a non-empty string")
    if "role_note" in s and not _text(s["role_note"]):
        errs.append(f"{w}.role_note: must be a non-empty string")
    perms = s.get("permissions")
    if "permissions" in s and not (isinstance(perms, dict) and all(isinstance(v, bool) for v in perms.values())):
        errs.append(f'{w}.permissions: must be an object {{"PERM_X": true|false}}')
        return
    live = identity.get(s.get("actor"))
    if perms and live is not None and s.get("status") in ("pass", "fail", "known") and not _text(s.get("role_note")):
        wrong = [p for p, want in sorted(perms.items()) if (p in live) != want]
        if wrong:
            warns.append(f"{w}: actor '{s.get('actor')}' differs live on {', '.join(wrong)} — add a role_note "
                         f"and judge by the live permissions")


def validate(doc, base, check_files=True, scenarios_doc=None):
    errs, warns = [], []
    if not isinstance(doc, dict):
        return ["$: the file must hold one JSON object"], warns
    for k in REQUIRED:
        if k not in doc:
            errs.append(f"$.{k}: missing")
    if doc.get("format") != 1:
        errs.append(f"$.format: must be 1, got {doc.get('format')!r}")
    for k in ("id", "scenarios_file", "summary"):
        if k in doc and not _text(doc[k]):
            errs.append(f"$.{k}: must be a non-empty string")
    level = doc.get("evidence_level")
    if level not in LEVELS:
        errs.append(f"$.evidence_level: must be one of {', '.join(LEVELS)}")

    pf = doc.get("preflight")
    stopped = False
    if not isinstance(pf, dict) or not {"status", "message", "fix"} <= pf.keys():
        errs.append("$.preflight: must be {status, message, fix}")
    else:
        if pf["status"] not in PREFLIGHT_CODES:
            errs.append(f"$.preflight.status: unknown code {pf['status']!r}")
        stopped = pf["status"] != "OK"
        if stopped and not (_text(pf.get("message")) and _text(pf.get("fix"))):
            errs.append("$.preflight: a stop needs a message and one fix line")
    t = doc.get("target")
    if not isinstance(t, dict) or "name" not in t or "origin" not in t:
        errs.append("$.target: must be {name, origin}")
    elif t.get("origin") is not None and not re.match(r"^https?://[^/?#]+$", str(t["origin"])):
        errs.append("$.target.origin: must be scheme://host[:port] or null")
    auth = doc.get("auth")
    if not isinstance(auth, dict):
        errs.append("$.auth: must be an object actor → status")
    else:
        for actor, st in auth.items():
            if st not in AUTH_CODES:
                errs.append(f"$.auth.{actor}: unknown status {st!r}")
    env = doc.get("environment")
    if env is not None and not isinstance(env, dict):
        errs.append("$.environment: must be an object")
    identity = _check_identity((env or {}).get("identity") if isinstance(env, dict) else None, errs)
    for k in ("started", "finished"):
        if k == "finished" and doc.get(k) is None:
            warns.append("$.finished: not set yet (run finalize)")
        elif k in doc and not _iso(doc[k]):
            errs.append(f"$.{k}: must be an ISO-8601 time")

    scs = doc.get("scenarios")
    if not isinstance(scs, list):
        errs.append("$.scenarios: must be a list")
        scs = []
    ids = []
    for i, s in enumerate(scs):
        w = f"$.scenarios[{i}]"
        if not isinstance(s, dict):
            errs.append(f"{w}: must be an object")
            continue
        if _text(s.get("id")):
            w = f"$.scenarios[{i}] ({s['id']})"
            if s["id"] in ids:
                errs.append(f"{w}.id: duplicate")
            ids.append(s["id"])
        else:
            errs.append(f"{w}.id: missing")
        if not _text(s.get("title")):
            errs.append(f"{w}.title: missing")
        st = s.get("status")
        if st not in STATUSES:
            errs.append(f"{w}.status: must be one of {', '.join(STATUSES)}")
            continue
        _check_url(f"{w}.url", s.get("url"), errs)
        if "covers" in s and not (isinstance(s["covers"], list) and all(_text(x) for x in s["covers"])):
            errs.append(f"{w}.covers: must be a list of strings")
        _check_role(w, s, identity, errs, warns)
        if st in ("pass", "fail", "known"):
            for k in ("expected", "actual"):
                if not _text(s.get(k)):
                    errs.append(f"{w}.{k}: required on a {st} scenario")
        if st in ("blocked", "skipped") and not _text(s.get("reason")):
            errs.append(f"{w}.reason: required on a {st} scenario")
        if st == "blocked" and s.get("reason") == "not run" and not stopped:
            warns.append(f"{w}: still 'not run'")
        if stopped and (st != "blocked" or s.get("reason") != "preflight"):
            errs.append(f"{w}: preflight stopped — must be blocked with reason \"preflight\"")
        if st in ("fail", "blocked"):
            _check_failure(f"{w}.failure", s.get("failure"), errs)
        files = _check_evidence(f"{w}.evidence", s.get("evidence", []), base, check_files, errs)
        images = [f for f in files if Path(f).suffix.lower() in IMAGE_EXT]
        if level == "none" and files:
            errs.append(f"{w}.evidence: evidence level none — no files")
        if level == "fail" and st in ("pass", "known", "skipped") and files:
            warns.append(f"{w}.evidence: level fail keeps files only for fail / blocked")
        if level in ("fail", "full") and st == "fail" and not images:
            warns.append(f"{w}.evidence: a failed scenario has no screenshot")
        if level == "full" and st in ("pass", "fail", "known") and not images:
            warns.append(f"{w}.evidence: level full wants one screenshot per scenario")

    counts, verdict, summary = roll_up(doc)
    if doc.get("counts") != counts:
        errs.append(f"$.counts: {doc.get('counts')} does not match the scenarios {counts} (run finalize)")
    if doc.get("verdict") != verdict:
        errs.append(f"$.verdict: {doc.get('verdict')!r} but the scenarios give {verdict!r} (run finalize)")
    if _text(doc.get("summary")) and not doc["summary"].startswith(verdict):
        errs.append("$.summary: must start with the verdict (run finalize)")

    for k in ("declined_ac", "created", "also_noticed", "live_fallbacks", "videos"):
        if k in doc and not isinstance(doc[k], list):
            errs.append(f"$.{k}: must be a list")
    for i, c in enumerate(doc.get("created") or []):
        if not isinstance(c, dict) or not _text(c.get("what")) or not _text(c.get("name")):
            errs.append(f"$.created[{i}]: must be {{what, name, url?}}")
        else:
            _check_url(f"$.created[{i}].url", c.get("url"), errs)
    noticed = doc.get("also_noticed") or []
    if noticed and level != "full":
        warns.append("$.also_noticed: only collected at evidence level full")
    if len(noticed) > 5:
        errs.append(f"$.also_noticed: max 5 notes, got {len(noticed)}")
    for i, n in enumerate(noticed):
        if not isinstance(n, dict) or not _text(n.get("note")):
            errs.append(f"$.also_noticed[{i}]: must be {{id, note, where, evidence}}")
        else:
            _check_evidence(f"$.also_noticed[{i}].evidence", n.get("evidence", []), base, check_files, errs)
    for i, v in enumerate(doc.get("videos") or []):
        f = v.get("file") if isinstance(v, dict) else v
        if not _text(f):
            errs.append(f"$.videos[{i}]: must name a file")
        elif check_files and not (base / f).is_file():
            errs.append(f"$.videos[{i}]: not found: {f}")

    if scenarios_doc is not None:
        want = [s.get("id") for s in scenarios_doc.get("scenarios") or [] if isinstance(s, dict)]
        missing = [x for x in want if x not in ids]
        extra = [x for x in ids if x not in want]
        if missing:
            errs.append(f"$.scenarios: missing scenarios from the scenario file: {', '.join(missing)}")
        if extra:
            errs.append(f"$.scenarios: ids not in the scenario file: {', '.join(extra)}")
        if (scenarios_doc.get("declined_ac") or []) != (doc.get("declined_ac") or []):
            errs.append("$.declined_ac: must be the scenario file's declined_ac, unchanged")
    return errs, warns


def load_pair(path):
    path = Path(path)
    doc = json.loads(path.read_text())
    sc = None
    if isinstance(doc, dict) and _text(doc.get("scenarios_file")):
        sp = path.parent / doc["scenarios_file"]
        if sp.is_file():
            try:
                sc = json.loads(sp.read_text())
            except ValueError:
                sc = None
    return doc, sc


def report(path, check_files):
    try:
        doc, sc = load_pair(path)
    except (OSError, ValueError) as e:
        print(f"ERROR {path}: cannot read JSON: {e}")
        return 2
    errs, warns = validate(doc, Path(path).parent, check_files, sc)
    if sc is None:
        warns.append("$.scenarios_file: not found next to the result; ids and declined_ac not cross-checked")
    for e in errs:
        print(f"ERROR {e}")
    for w in warns:
        print(f"WARN {w}")
    if errs:
        return 1
    print(f"OK {path}: {doc['summary']}")
    return 0


def finalize(path, check_files):
    path = Path(path)
    doc = json.loads(path.read_text())
    doc["counts"], doc["verdict"], doc["summary"] = roll_up(doc)
    if not doc.get("finished"):
        doc["finished"] = now()
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    return report(path, check_files)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("scenarios")
    i.add_argument("--out", required=True)
    i.add_argument("--target")
    i.add_argument("--origin")
    i.add_argument("--evidence", choices=LEVELS, default="fail")
    i.add_argument("--preflight", help="a stop record json file, or - for stdin")
    for name in ("finalize", "validate"):
        p = sub.add_parser(name)
        p.add_argument("result")
        p.add_argument("--no-files", action="store_true", help="do not check that evidence files exist")
    a = ap.parse_args(argv)
    if a.cmd == "init":
        pf = None
        if a.preflight:
            pf = json.loads(sys.stdin.read() if a.preflight == "-" else Path(a.preflight).read_text())
        out, doc = init(a.scenarios, a.out, a.target, a.origin, a.evidence, pf)
        print(f"{out}  ({doc['summary']})")
        return 0
    if a.cmd == "finalize":
        return finalize(a.result, not a.no_files)
    return report(a.result, not a.no_files)


if __name__ == "__main__":
    sys.exit(main())
