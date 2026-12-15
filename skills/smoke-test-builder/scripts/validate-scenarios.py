#!/usr/bin/env python3
"""Validate a smoke scenario file (format 1, D17). Python stdlib only.

  validate-scenarios.py <task>-<slug>-smoke-scenarios.json

Shape:
  {
    "format": 1,                                   required, 1
    "id": "FNA-15986-smoke",                       required
    "source": "FNA-15986 spec AC-1..AC-6",         optional: where the scenarios came from
    "target": "dev1.example.com",                  required: a host of the server list, or a URL
    "profiles": ["sso-stateless"],                 optional: the runner stops when one is not live (it reads them)
    "scenarios": [                                 required, at least one — or empty when every AC is
                                                   declined (an all-declined record: nothing to run)
      { "id": "S1", "title": "…", "actor": "admin", "route": "/users",
        "covers": ["AC-1"],                        optional
        "role": "admin",                           optional: the product role the scenario is written for
                                                   (a role of project.md's Roles table)
        "permissions": {"PERM_USER_INVITE": true}, optional: the permissions the expected result depends
                                                   on; true = the role has it, false = it does not
        "steps": ["Open Admin → Users."],          required, at least one
        "expected": "…",                           required
        "target": "dev3.example.com", "profiles": [] }   optional: a cross-server scenario
    ],
    "declined_ac": [ { "id": "AC-4", "reason": "needs email" } ]   optional
  }
Unknown keys are errors (the builder is the only writer; a typo must not pass).

Prints `OK <file>: <n> scenarios, <m> declined` (+ "— all AC declined, nothing to run" for an
all-declined record) or one `ERROR <where>: <what>` line per problem,
plus `WARN …` lines. Exit 0 = valid, 1 = invalid, 2 = cannot read the file.
"""

import argparse
import json
import re
import sys
from pathlib import Path

TOP_REQ = {"format", "id", "target", "scenarios"}
TOP_OPT = {"source", "profiles", "declined_ac"}
SC_REQ = {"id", "title", "actor", "route", "steps", "expected"}
SC_OPT = {"covers", "target", "profiles", "role", "permissions"}
PERM_RE = re.compile(r"^\S+$")
DECL_KEYS = {"id", "reason"}


def is_text(v):
    return isinstance(v, str) and v.strip() != ""


def is_text_list(v, allow_empty=True):
    return isinstance(v, list) and all(is_text(x) for x in v) and (allow_empty or len(v) > 0)


def validate(doc):
    """→ (errors, warnings), each a list of 'where: what' strings."""
    errs, warns = [], []
    if not isinstance(doc, dict):
        return ["$: the file must hold one JSON object"], warns
    for k in sorted(TOP_REQ - doc.keys()):
        errs.append(f"$.{k}: missing")
    for k in sorted(doc.keys() - TOP_REQ - TOP_OPT):
        errs.append(f"$.{k}: unknown key")
    if "format" in doc and doc["format"] != 1:
        errs.append(f"$.format: must be 1, got {doc['format']!r}")
    for k in ("id", "target"):
        if k in doc and not is_text(doc[k]):
            errs.append(f"$.{k}: must be a non-empty string")
    if "source" in doc and not is_text(doc["source"]):
        errs.append("$.source: must be a non-empty string")
    if "profiles" in doc and not is_text_list(doc["profiles"]):
        errs.append("$.profiles: must be a list of strings")

    covered = set()
    scs = doc.get("scenarios")
    if "scenarios" in doc and not isinstance(scs, list):
        errs.append("$.scenarios: must be a list")
        scs = []
    elif "scenarios" in doc and not scs and not doc.get("declined_ac"):
        errs.append("$.scenarios: empty — write at least one scenario, or decline every AC in declined_ac")
    seen = set()
    for i, s in enumerate(scs or []):
        w = f"$.scenarios[{i}]"
        if not isinstance(s, dict):
            errs.append(f"{w}: must be an object")
            continue
        if is_text(s.get("id")):
            w = f"$.scenarios[{i}] ({s['id']})"
            if s["id"] in seen:
                errs.append(f"{w}.id: duplicate id")
            seen.add(s["id"])
        for k in sorted(SC_REQ - s.keys()):
            errs.append(f"{w}.{k}: missing")
        for k in sorted(s.keys() - SC_REQ - SC_OPT):
            errs.append(f"{w}.{k}: unknown key")
        for k in ("id", "title", "actor", "expected", "target", "role"):
            if k in s and not is_text(s[k]):
                errs.append(f"{w}.{k}: must be a non-empty string")
        if "route" in s:
            r = s["route"]
            if not is_text(r) or not (r.startswith("/") or re.match(r"^https?://", r)):
                errs.append(f"{w}.route: must start with / (or be a full http(s) URL)")
        if "steps" in s and not is_text_list(s["steps"], allow_empty=False):
            errs.append(f"{w}.steps: must be a non-empty list of non-empty strings")
        if "covers" in s:
            if not is_text_list(s["covers"]):
                errs.append(f"{w}.covers: must be a list of strings")
            else:
                covered.update(s["covers"])
        if "permissions" in s:
            perms = s["permissions"]
            if not (isinstance(perms, dict) and perms and all(isinstance(k, str) and PERM_RE.match(k)
                                                               and isinstance(v, bool) for k, v in perms.items())):
                errs.append(f'{w}.permissions: must be a non-empty object {{"PERM_X": true|false}}')
        if "profiles" in s:
            if not is_text_list(s["profiles"]):
                errs.append(f"{w}.profiles: must be a list of strings")
            if "target" not in s:
                warns.append(f"{w}.profiles: set without its own target (applies to the file's target)")

    decl = doc.get("declined_ac", [])
    if not isinstance(decl, list):
        errs.append("$.declined_ac: must be a list")
        decl = []
    declined = set()
    for i, d in enumerate(decl):
        w = f"$.declined_ac[{i}]"
        if not isinstance(d, dict):
            errs.append(f"{w}: must be an object with id and reason")
            continue
        for k in sorted(DECL_KEYS - d.keys()):
            errs.append(f"{w}.{k}: missing")
        for k in sorted(d.keys() - DECL_KEYS):
            errs.append(f"{w}.{k}: unknown key")
        for k in DECL_KEYS & d.keys():
            if not is_text(d[k]):
                errs.append(f"{w}.{k}: must be a non-empty string")
        if is_text(d.get("id")):
            if d["id"] in declined:
                errs.append(f"{w}.id: {d['id']} declined twice")
            declined.add(d["id"])
    for ac in sorted(covered & declined):
        warns.append(f"$: {ac} is both covered by a scenario and declined")
    return errs, warns


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    a = ap.parse_args(argv)
    try:
        doc = json.loads(Path(a.file).read_text())
    except (OSError, ValueError) as e:
        print(f"ERROR {a.file}: cannot read JSON: {e}")
        return 2
    errs, warns = validate(doc)
    for e in errs:
        print(f"ERROR {e}")
    for w in warns:
        print(f"WARN {w}")
    if errs:
        return 1
    n = len(doc["scenarios"])
    m = len(doc.get("declined_ac") or [])
    tail = " — all AC declined, nothing to run" if n == 0 else ""
    print(f"OK {a.file}: {n} scenario{'s' if n != 1 else ''}, {m} declined{tail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
