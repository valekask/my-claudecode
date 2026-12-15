#!/usr/bin/env python3
"""Smoke result json (format 1, D32): create the skeleton, derive the roll-up, validate. Stdlib only.

  result.py init <scenarios.json> --out <dir> [--target <name>] [--origin <url>]
                 [--evidence none|fail|full] [--preflight <json file | ->]
  result.py finalize <result.json> [--no-files]      counts + verdict + summary + finished, validated
                                                     before it is written
  result.py validate <result.json> [--no-files]

init writes <dir>/<base>-smoke-result.json (<base> = the scenario file name without
-smoke-scenarios.json). Every scenario starts as `blocked` / "not run"; the runner changes each one
it runs. --preflight takes a stop record {"status", "message", "fix"} (from preflight.py or
login.py --json): on a non-OK status every scenario is `blocked` with reason "preflight".
login.py codes map to the preflight codes: REFUSED → LOGIN_REFUSED, MANUAL_NEEDED → LOGIN_FAILED.

Roll-up: verdict `blocked` when preflight is not OK or there are no scenarios; else `fail` when any
scenario fails; else `blocked` when any is blocked; else `pass` (skipped and known allowed).

finalize validates the new result before it writes it; an invalid result is written with verdict
`blocked` (summary "blocked — invalid result …"), so a stale or wrong `pass` never stays on disk.
validate checks the result against its scenario file (`scenarios_file`, relative to the result), which
must exist and pass the builder's validate-scenarios.py: the same file content (`scenarios_sha256`), the
same ids, and per scenario the same title, actor, expected, covers, role, permissions and target;
`declined_ac` unchanged; and `finished` set. Every pass / fail / known scenario needs a REUSED or LOGGED_IN
login of its actor in `auth`, and the profiles the scenario file expects for its target observed live in
`environment.profiles.<target>`. A login failure in `auth` must have stopped the run (preflight not OK).

Cross-server scenarios (a scenario with its own `target`): init copies the target into the row, and the
actor key in `auth` and `environment.identity` is `<target>.<actor>` for them (plain `<actor>` for the
run's target), so the same actor name on two servers never shares one record.

What the agent observed in the app (project.md says where to read it), still format 1:
  environment.profiles.<target> = [..]   the live profiles of that target
  environment.identity.<actor> = {"permissions": [..] | null, "roles"?: [..], "error"?: "…"}
                                 the logged-in account's permissions (null + error: not read)
  scenario "role", "permissions"  copied from the scenario file by init
  scenario "role_note"            set by the runner when the actor's live permissions differ from the
                                 usual set of the scenario's role; the status is judged by the permissions
A scenario whose `permissions` disagree with its actor's live permissions and that has no role_note
is a WARN.

Failure objects hold only step, step_text, selector, url, console, requests (D32): no query string
anywhere in them, and no code, token, state or bearer. validate reports them as ERRORs; finalize first
removes them (and a secret-like query from a scenario url) and says so in a WARN, so a secret never goes
back to disk.

validate prints `OK <file>: <summary>` or `ERROR …` lines (+ `WARN …`). Exit 0 valid, 1 invalid,
2 unreadable. Unknown top-level keys (for example `tree`) are allowed: consumers ignore them.
"""

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

STATUSES = ("pass", "fail", "blocked", "skipped", "known")
LEVELS = ("none", "fail", "full")
PREFLIGHT_CODES = {"OK", "NO_PROJECT", "BAD_CONFIG", "NO_SERVER", "NO_CREDS", "UNREACHABLE",
                   "PROFILE_MISMATCH", "LOGIN_REFUSED", "LOGIN_FAILED"}
LOGIN_TO_PREFLIGHT = {"REFUSED": "LOGIN_REFUSED", "MANUAL_NEEDED": "LOGIN_FAILED"}
AUTH_CODES = {"REUSED", "LOGGED_IN", "REFUSED", "LOGIN_FAILED", "MANUAL_NEEDED", "UNREACHABLE",
              "NO_CREDS", "NOT_USED"}
AUTH_OK = {"REUSED", "LOGGED_IN", "NOT_USED"}  # NOT_USED: an actor no scenario ran with
LOGGED_IN = {"REUSED", "LOGGED_IN"}
FAILURE_KEYS = ("step", "step_text", "selector", "url", "console", "requests")
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
SECRET_KEY = re.compile(r"(?<![\w-])(code|token|access_token|id_token|refresh_token|state|session_state|"
                        r"password|passwd|pwd|secret|api_key|apikey|sid)=(?!\*\*\*)[^\s&#\"']*", re.I)
SECRET_VALUE = re.compile(r"\bBearer\s+(?!\*\*\*)[\w.~+/=-]{8,}|\beyJ[\w-]{8,}\.[\w-]{8,}[\w.-]*", re.I)
QUERY = re.compile(r"((?:https?://|/)[^\s?#\"']*(?:#[^\s?\"']*)?)\?[^\s#\"']*")  # a URL or path with a query
SAME_AS_SOURCE = ("title", "actor", "expected", "covers", "role", "permissions", "target")
BUILDER_VALIDATOR = Path(__file__).resolve().parents[2] / "smoke-test-builder" / "scripts" / "validate-scenarios.py"
REQUIRED = ("format", "id", "scenarios_file", "verdict", "summary", "preflight", "target", "auth",
            "evidence_level", "counts", "scenarios", "declined_ac", "created", "also_noticed",
            "live_fallbacks", "videos", "started", "finished")


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def empty_failure():
    return {"step": None, "step_text": None, "selector": None, "url": None, "console": [], "requests": []}


# ---------------------------------------------------------------- roll-up


def _list(v):
    return v if isinstance(v, list) else []


def tally(doc):
    counts = {k: 0 for k in STATUSES}
    for s in _list(doc.get("scenarios")):
        if isinstance(s, dict) and isinstance(s.get("status"), str) and s["status"] in counts:
            counts[s["status"]] += 1
    return counts


def actor_key(s, main_target=None):
    """The key of a scenario's actor in `auth` and `environment.identity`: `<target>.<actor>` for a
    scenario with its own target (another server), else `<actor>`. None when the actor is not text."""
    actor = s.get("actor") if isinstance(s, dict) else None
    if not isinstance(actor, str):
        return None
    t = s.get("target")
    return f"{t}.{actor}" if isinstance(t, str) and t and t != main_target else actor


def roll_up(doc):
    counts = tally(doc)
    pf = doc.get("preflight", {})
    if not isinstance(pf, dict) or pf.get("status", "OK") != "OK" or not _list(doc.get("scenarios")):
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
    raw = Path(scenarios_path).read_bytes()
    sc = json.loads(raw)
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
        for k in ("role", "permissions", "target"):
            if k in s:
                row[k] = s[k]
        scenarios.append(row)
    doc = {
        "format": 1,
        "id": sc.get("id"),
        "scenarios_file": os.path.relpath(Path(scenarios_path).resolve(), out.parent.resolve()),
        "scenarios_sha256": hashlib.sha256(raw).hexdigest(),
        "verdict": "blocked",
        "summary": "",
        "preflight": pf,
        "target": {"name": target or sc.get("target"), "origin": origin},
        "environment": {"profiles": {}, "identity": {}},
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
    write_json(out, doc)
    return out, doc


def write_json(path, doc):
    """Write through a temp file + rename: a reader never sees a half-written result."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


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


def _secret(text):
    return bool(SECRET_KEY.search(text) or SECRET_VALUE.search(text))


def _check_url(where, url, errs, query=True):
    if url is None:
        return
    if not isinstance(url, str):
        errs.append(f"{where}: must be a string or null")
        return
    try:
        parts = urlsplit(url)
        parts.port
    except ValueError:
        errs.append(f"{where}: not a valid URL")
        return
    if _secret(url):
        errs.append(f"{where}: carries a secret-like value (code=/token=/state=/Bearer …); drop the query")
    elif not query and (parts.query or "?" in parts.fragment):
        errs.append(f"{where}: no query string in a failure (D32), a hash route's included; keep scheme, host, "
                    "path and the hash path")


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
    extra = sorted(str(k) for k in set(f) - set(FAILURE_KEYS))
    if extra:
        errs.append(f"{where}: only {', '.join(FAILURE_KEYS)} are allowed (no headers or bodies): {extra}")
    if f.get("step") is not None and not isinstance(f["step"], int):
        errs.append(f"{where}.step: must be a step number or null")
    _check_url(f"{where}.url", f.get("url"), errs, query=False)
    con = f.get("console", [])
    if not isinstance(con, list):
        errs.append(f"{where}.console: must be a list")
    else:
        if len(con) > 5:
            errs.append(f"{where}.console: max 5 entries, got {len(con)}")
        for i, line in enumerate(con):
            if not isinstance(line, str) or len(line) > 300:
                errs.append(f"{where}.console[{i}]: must be a string of max 300 chars")
            elif _secret(line) or QUERY.search(line):
                errs.append(f"{where}.console[{i}]: carries a query string or a secret-like value "
                            "(code=/token=/Bearer …); cut it from the line")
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


def _check_role(w, s, identity, errs, warns, key):
    if "role" in s and not _text(s["role"]):
        errs.append(f"{w}.role: must be a non-empty string")
    if "role_note" in s and not _text(s["role_note"]):
        errs.append(f"{w}.role_note: must be a non-empty string")
    perms = s.get("permissions")
    if "permissions" in s and not (isinstance(perms, dict) and all(isinstance(v, bool) for v in perms.values())):
        errs.append(f'{w}.permissions: must be an object {{"PERM_X": true|false}}')
        return
    live = identity.get(key) if key else None
    if perms and live is not None and s.get("status") in ("pass", "fail", "known") and not _text(s.get("role_note")):
        wrong = [p for p, want in sorted(perms.items()) if (p in live) != want]
        if wrong:
            warns.append(f"{w}: actor '{s.get('actor')}' differs live on {', '.join(wrong)} — add a role_note "
                         f"and judge by the live permissions")


def validate(doc, base, check_files=True, scenarios_doc=None, scenarios_sha=None):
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
        if not isinstance(pf["status"], str) or pf["status"] not in PREFLIGHT_CODES:
            errs.append(f"$.preflight.status: unknown code {pf['status']!r}")
        stopped = pf["status"] != "OK"
        if stopped and not (_text(pf.get("message")) and _text(pf.get("fix"))):
            errs.append("$.preflight: a stop needs a message and one fix line")
    t = doc.get("target")
    main_target = t.get("name") if isinstance(t, dict) else None
    if not isinstance(t, dict) or "name" not in t or "origin" not in t:
        errs.append("$.target: must be {name, origin}")
    elif t.get("origin") is not None and not re.match(r"^https?://[^/?#]+$", str(t["origin"])):
        errs.append("$.target.origin: must be scheme://host[:port] or null")
    auth = doc.get("auth")
    if not isinstance(auth, dict):
        errs.append("$.auth: must be an object actor → status")
    else:
        for actor, st in auth.items():
            if not isinstance(st, str) or st not in AUTH_CODES:
                errs.append(f"$.auth.{actor}: unknown status {st!r}")
            elif st not in AUTH_OK and not stopped:
                errs.append(f"$.auth.{actor}: {st} is a stop — re-init with --preflight <the login json> "
                            "(every scenario blocked)")
    env = doc.get("environment")
    if env is not None and not isinstance(env, dict):
        errs.append("$.environment: must be an object")
    env = env if isinstance(env, dict) else {}
    identity = _check_identity(env.get("identity"), errs)
    live_profiles = env.get("profiles", {})
    if not isinstance(live_profiles, dict) or not all(
            isinstance(v, list) and all(_text(x) for x in v) for v in live_profiles.values()):
        errs.append("$.environment.profiles: must be an object target → [observed profiles]")
        live_profiles = {}
    for k in ("started", "finished"):
        if k == "finished" and doc.get(k) is None:
            errs.append("$.finished: not set (run finalize)")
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
        if "target" in s and not _text(s["target"]):
            errs.append(f"{w}.target: must be a server name or URL")
        key = actor_key(s, main_target)
        _check_role(w, s, identity, errs, warns, key)
        if st in ("pass", "fail", "known"):
            for k in ("expected", "actual"):
                if not _text(s.get(k)):
                    errs.append(f"{w}.{k}: required on a {st} scenario")
            if isinstance(auth, dict) and auth.get(key) not in LOGGED_IN:
                errs.append(f"{w}: ran as '{key}', but $.auth.{key} is {auth.get(key)!r} — record the login "
                            "outcome (REUSED / LOGGED_IN) of every account a scenario ran with")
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

    if not scs and isinstance(doc.get("scenarios"), list):
        errs.append("$.scenarios: empty — nothing was verified (an all-declined scenario file is not run)")
    for k in ("declined_ac", "created", "also_noticed", "live_fallbacks", "videos"):
        if k in doc and not isinstance(doc[k], list):
            errs.append(f"$.{k}: must be a list")
    for i, c in enumerate(_list(doc.get("created"))):
        if not isinstance(c, dict) or not _text(c.get("what")) or not _text(c.get("name")):
            errs.append(f"$.created[{i}]: must be {{what, name, url?}}")
        else:
            _check_url(f"$.created[{i}].url", c.get("url"), errs)
    noticed = _list(doc.get("also_noticed"))
    if noticed and level != "full":
        warns.append("$.also_noticed: only collected at evidence level full")
    if len(noticed) > 5:
        errs.append(f"$.also_noticed: max 5 notes, got {len(noticed)}")
    for i, n in enumerate(noticed):
        if not isinstance(n, dict) or not _text(n.get("note")):
            errs.append(f"$.also_noticed[{i}]: must be {{id, note, where, evidence}}")
        else:
            _check_evidence(f"$.also_noticed[{i}].evidence", n.get("evidence", []), base, check_files, errs)
    for i, v in enumerate(_list(doc.get("videos"))):
        f = v.get("file") if isinstance(v, dict) else v
        if not _text(f):
            errs.append(f"$.videos[{i}]: must name a file")
        elif check_files and not (base / f).is_file():
            errs.append(f"$.videos[{i}]: not found: {f}")

    if isinstance(scenarios_doc, dict):
        src = {s.get("id"): s for s in _list(scenarios_doc.get("scenarios"))
               if isinstance(s, dict) and _text(s.get("id"))}
        _check_profiles(scs, src, scenarios_doc, main_target, live_profiles, stopped, errs)
        want = list(src)
        missing = [x for x in want if x not in ids]
        extra = [x for x in ids if x not in want]
        if missing:
            errs.append(f"$.scenarios: missing scenarios from the scenario file: {', '.join(missing)}")
        if extra:
            errs.append(f"$.scenarios: ids not in the scenario file: {', '.join(extra)}")
        for i, s in enumerate(scs):
            if not isinstance(s, dict) or not _text(s.get("id")) or s["id"] not in src:
                continue
            changed = [k for k in SAME_AS_SOURCE if _differs(k, s, src[s["id"]])]
            if changed:
                errs.append(f"$.scenarios[{i}] ({s['id']}): {', '.join(changed)} differ from the scenario file "
                            "— the result must describe the scenario that was reviewed")
        if (scenarios_doc.get("declined_ac") or []) != (doc.get("declined_ac") or []):
            errs.append("$.declined_ac: must be the scenario file's declined_ac, unchanged")
        if scenarios_sha and doc.get("scenarios_sha256") != scenarios_sha:
            errs.append("$.scenarios_sha256: missing, or the scenario file changed after this run started — "
                        "run it again")
    return errs, warns


def _check_profiles(scs, src, scenarios_doc, main_target, live, stopped, errs):
    """Every executed scenario's expected profiles (from the reviewed file) are observed live on its target."""
    if stopped:
        return
    missing = {}
    for s in scs:
        if not isinstance(s, dict) or s.get("status") not in ("pass", "fail", "known") or s.get("id") not in src:
            continue
        sc = src[s["id"]]
        own = isinstance(sc.get("target"), str) and sc["target"] != main_target
        want = set(_list(sc.get("profiles"))) | (set() if own else set(_list(scenarios_doc.get("profiles"))))
        target = sc["target"] if own else main_target
        have = live.get(target)
        gap = want - set(have or []) if have is not None else want
        if gap:
            missing.setdefault(str(target), (have is None, set()))[1].update(gap)
    for target, (unread, gap) in sorted(missing.items()):
        errs.append(f"$.environment.profiles.{target}: " + (
            "not recorded, but the scenarios expect profiles — read them, or stop with PROFILE_MISMATCH"
            if unread else f"expected {sorted(gap)} not live — a PROFILE_MISMATCH stop, not a run"))


def _differs(k, row, src):
    """True when a result row changed a field the reviewed scenario fixed. `expected` may be left out of
    a row; an omitted `covers` is an empty list. Values are compared as they are (no conversion)."""
    if k == "expected" and k not in row:
        return False
    if k == "covers":
        return (row.get(k) or []) != (src.get(k) or [])
    return (k in row or k in src) and row.get(k) != src.get(k)


def load_scenarios(path, doc):
    """The scenario file a result names. → (scenarios doc | None, problem | None, sha256 | None)"""
    if not isinstance(doc, dict) or not _text(doc.get("scenarios_file")):
        return None, "$.scenarios_file: missing", None
    sp = Path(path).parent / doc["scenarios_file"]
    try:
        raw = sp.read_bytes()
    except OSError:
        return None, f"$.scenarios_file: not found: {sp}", None
    try:
        sc = json.loads(raw)
    except ValueError:
        return None, f"$.scenarios_file: not valid JSON: {sp}", None
    if not isinstance(sc, dict):
        return None, f"$.scenarios_file: must hold one JSON object: {sp}", None
    problems = builder_errors(sc)
    if problems:
        return None, f"$.scenarios_file: not a valid scenario file ({'; '.join(problems[:3])})", None
    return sc, None, hashlib.sha256(raw).hexdigest()


def builder_errors(sc):
    """The builder's validate-scenarios.py errors for the scenario file ([] when the builder is not installed
    next to this skill — then only the comparison below checks it)."""
    if not BUILDER_VALIDATOR.is_file():
        return []
    spec = importlib.util.spec_from_file_location("validate_scenarios", BUILDER_VALIDATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.validate(sc)[0]


def scrub_text(text, query=True):
    """`text` without secret-like values (key=***, Bearer ***) and, with `query`, without URL query strings.
    → (text, number of changes)"""
    n = 0
    for rx, repl in ((SECRET_KEY, lambda m: m.group(1) + "=***"), (SECRET_VALUE, "***"),
                     *(((QUERY, r"\1"),) if query else ())):
        text, k = rx.subn(repl, text)
        n += k
    return text, n


def scrub_url(url):
    """A failure URL without its query string (also a hash route's). → (url, changed)"""
    try:
        p = urlsplit(url)
    except ValueError:
        return url, False
    frag = p.fragment.split("?", 1)[0]
    if not p.query and frag == p.fragment:
        return url, False
    return p._replace(query="", fragment=frag).geturl(), True


def scrub_failure(f):
    """Remove query strings and secret-like values from one failure object in place. → number of changes"""
    if not isinstance(f, dict):
        return 0
    n = 0
    if isinstance(f.get("url"), str):
        f["url"], changed = scrub_url(f["url"])
        f["url"], k = scrub_text(f["url"])
        n += changed + k
    if isinstance(f.get("console"), list):
        for i, line in enumerate(f["console"]):
            if isinstance(line, str):
                f["console"][i], k = scrub_text(line)
                n += k
    for r in _list(f.get("requests")):
        if isinstance(r, dict) and isinstance(r.get("path"), str) and ("?" in r["path"] or "#" in r["path"]):
            r["path"] = re.split(r"[?#]", r["path"], maxsplit=1)[0] or "/"
            n += 1
    return n


def scrub(doc):
    """Scrub every failure object and every scenario url that holds a secret. → number of changes"""
    n = 0
    for s in _list(doc.get("scenarios")):
        if not isinstance(s, dict):
            continue
        n += scrub_failure(s.get("failure"))
        if isinstance(s.get("url"), str) and _secret(s["url"]):
            s["url"], k = scrub_text(s["url"], query=False)
            n += k
    return n


def load_pair(path):
    path = Path(path)
    doc = json.loads(path.read_text())
    return doc, load_scenarios(path, doc)[0]


def check(path, doc, check_files):
    """validate() plus the scenario file: a result that cannot be compared with it is invalid."""
    sc, problem, digest = load_scenarios(path, doc)
    errs, warns = validate(doc, Path(path).parent, check_files, sc, digest)
    if problem:
        errs.append(f"{problem} — the result cannot be checked against the reviewed scenarios")
    return errs, warns


def _print(errs, warns):
    for e in errs:
        print(f"ERROR {e}")
    for w in warns:
        print(f"WARN {w}")


def report(path, check_files):
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        print(f"ERROR {path}: cannot read JSON: {e}")
        return 2
    errs, warns = check(path, doc, check_files)
    _print(errs, warns)
    if errs:
        return 1
    print(f"OK {path}: {doc['summary']}")
    return 0


def finalize(path, check_files):
    """Roll up, validate the candidate, then write it. Invalid → written as blocked, exit 1."""
    path = Path(path)
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        print(f"ERROR {path}: cannot read JSON: {e}")
        return 2
    if not isinstance(doc, dict):
        print(f"ERROR {path}: the file must hold one JSON object")
        return 1
    doc["counts"], doc["verdict"], doc["summary"] = roll_up(doc)
    if not doc.get("finished"):
        doc["finished"] = now()
    scrubbed = scrub(doc)
    errs, warns = check(path, doc, check_files)
    if scrubbed:
        warns.append(f"finalize removed {scrubbed} query string(s) or secret-like value(s) from the failure "
                     "details — do not copy them next time (D32)")
    if errs:
        doc["verdict"] = "blocked"
        doc["summary"] = f"blocked — invalid result ({len(errs)} error{'s' if len(errs) != 1 else ''}); " \
                         "fix them and run result.py finalize again"
    write_json(path, doc)
    _print(errs, warns)
    if errs:
        return 1
    print(f"OK {path}: {doc['summary']}")
    return 0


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
