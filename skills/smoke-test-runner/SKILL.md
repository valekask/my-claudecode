---
name: smoke-test-runner
description: Run a smoke scenario file (`<task>-<slug>-smoke-scenarios.json`, from `smoke-test-builder`) in a real browser and write a machine-readable result json (format 1) with a pass/fail/blocked verdict, a failure object for every failed or blocked scenario, and evidence at the chosen level (`--evidence none|fail|full`). Drives the browser via `drive-browser` (preflight, login per actor, navigation). Renders an HTML report only on request. Verify-and-report ONLY — never edits the scenario file, fixes code, ships, or updates trackers. Use at a verify gate or standalone.
model: sonnet
effort: high
---

# Smoke-test runner

Runs a **scenario file** and writes a **result file**. The main reader of the result is an
agent (read the verdict, fix the failures), so the result json is the product; the HTML
report is a view rendered on demand (D30).

It **reuses `drive-browser`** for all browser work. It owns only *running the given
scenarios* and *what the result means*. Writing scenarios belongs to `smoke-test-builder`.

**Announce at start:** "I'm using the smoke-test-runner skill."

Script paths below are relative to `~/.claude/skills/`.

## Safety (D18) — read before every run

> You work on a real, shared environment. Other people use it. Do not delete or disable real
> users or their data. Change only what you created in this run. If a step needs a delete or
> a disable, stop and ask first.

- Soft delete, disable and delete: by default only check that the control is **visible and
  clickable** — do not press it (D14). Pressing it needs the person's "yes" in this session,
  and only on an object this run created. No "yes" → the scenario is `skipped`, reason
  "needs a delete — asked, not confirmed (D18)".
- Write only on a server with `writes = true` in `servers.toml`. On any other server, stay
  read-only; a scenario that must write is `skipped`, reason "server is read-only".
- Name what you create with the project's prefix and the run id (`.test-browser/test-data.md`
  says how) and log every created object in `created` (what, name, URL) — this is the list a
  person uses to clean up.
- The project's `.test-browser/` adds facts (prefixes, sandbox); it never relaxes this rule.

## Boundary (defend it)

- **Run + report only.** Never edit the scenario file, fix code, ship, push or edit trackers.
  A `fail` is reported; the fix loop lives outside this skill.
- **Driving belongs to `drive-browser`.** Use its scripts for preflight and login; never type
  a password, never read `credentials.toml`.
- **Halt on non-`pass`** — report and stop; never advance or ship.

## Inputs

| Input | Default |
|---|---|
| scenario file (required) | — |
| `--target <server|url>` | the file's `target` |
| `--evidence none\|fail\|full` | `fail` |
| output dir | the scenario file's dir when it is a task dir; ad-hoc: `.test-browser/.temp/<run-id>/` |
| run id | `<YYYYMMDD-HHMMSS>` |
| `with video` | off — video only when the caller asks |
| `reap` | off — keep the login sessions (headless ones end after 1 h idle) |

## The process

### 1 — Check the input

```sh
smoke-test-builder/scripts/validate-scenarios.py <scenarios.json>
```

Not `OK` → stop and report the `ERROR` lines to the caller. Do not run and do not fix the
file — that is the builder's job.

### 2 — Result skeleton

```sh
smoke-test-runner/scripts/result.py init <scenarios.json> --out <dir> --target <t> --evidence <level>
```

Every scenario starts as `blocked` / "not run". You fill in each one you run.

### 3 — Preflight (D15)

```sh
drive-browser/scripts/preflight.py --target <t> --actors <actors of the file> [--profiles <file profiles>] --json
```

A scenario with its own `target` gets its own preflight. On a stop (`status` ≠ `OK`):
`result.py init … --preflight <the json>` (every scenario `blocked`, reason "preflight"),
then step 7. Never work around a stop.

### 4 — Log in, one session per actor

```sh
drive-browser/scripts/login.py <id>-<server>-<actor> --server <t> --actor <actor> --run <run-id> --json
```

Record each outcome in `auth` (`{"admin": "LOGGED_IN"}`). Anything but `REUSED` /
`LOGGED_IN` is a stop: re-init with `--preflight <login json>` (`REFUSED` → `LOGIN_REFUSED`,
others → `LOGIN_FAILED`) and go to step 7. Do not call `login.py` again for that account
in this run (the script allows 2 submits anyway).

**Identity (D37):** when the project has `[identity]` (`tbcontext.py` → `identity` not null),
each login record carries `identity`. Record it per actor in `environment.identity.<actor>`
(`{"permissions": [...], "roles": [...]}`; `roles` only when the project names them). Not read
(`permissions: null` + `error`) → record it as is and go on; it is never a stop.

**Profiles:** when the file has `profiles` and preflight could not read them
(`profiles_live` null), read them in the session (`drive-browser` → Preflight). Record
`environment.profiles` and `environment.profiles_expected`. An expected profile that is not
live is a stop with `PROFILE_MISMATCH` (live vs expected in the message). Extra live profiles
are fine: the check is expected ⊆ live.

### 5 — Run each scenario

In the actor's session, through `drive-browser`:

- Open origin + `route`; wait for the page's load landmark (app-map). Record the full `url`
  you tested — **without** a query string that carries a code, a token or a state.
- Do the `steps`; a selector the app-map does not have is resolved live and noted in
  `live_fallbacks` (never rewrite the app-map).
- **Role vs live permissions** (a scenario with `role`, when the actor's identity was read):
  compare the actor's live permissions with the **usual set** of that role (app-map *Roles*
  table) — only the permissions that matter for this scenario (its `permissions`, or the ones
  the *Permissions* table ties to its pages and actions). They differ → set `role_note` (one
  line: role, the permission, usual vs live) and **judge by the live permissions**: the screen
  must show what the live permissions unlock (*Permissions* table), not what the role usually
  sees. When that flips the scenario's check (the actor cannot do what the AC needs), add
  "AC not proven with this actor" to the note. Never fail the app for an account's
  non-standard permissions.
- Compare what you see with `expected`. Set `status` and `actual` (what the screen shows,
  in one or two sentences):

| Status | When |
|---|---|
| `pass` | the expected result is visible |
| `fail` | the test ran and the result is wrong |
| `blocked` | the scenario could not run to the end (page error before the check, crash, missing test data) — set `reason` |
| `skipped` | not run on purpose (D18, read-only server) — set `reason` |
| `known` | the deviation is documented (app-map or ticket) — say where in `actual` |

- **Every `fail` and `blocked` scenario gets a `failure` object, at every evidence level** —
  it is what the fixing agent reads:
  `step` (number) and `step_text`, `selector` (the one that failed, or null), `url`,
  `console` (max 5 error lines, each max 300 chars — `playwright-cli -s=<s> console error`),
  `requests` (only failed ones — status ≥ 400 or a network error — max 10, grouped as
  `{method, path, status, count}`). **Never** headers, bodies, cookies, query strings or
  tokens.

### 6 — Evidence (D31)

| Level | Files |
|---|---|
| `none` | no files at all; `evidence: []` everywhere |
| `fail` (default) | for each `fail` / `blocked` scenario only: one screenshot + one console dump |
| `full` | one screenshot per scenario (pass too), plus up to 5 `also_noticed` notes |

Screenshot rules (all levels that take one):

- Take it when the expected result is visible (on a `fail`: when it should be visible). Save
  as `assets/smoke/S<n>-<short>.png` under the output dir. More only when one screen can't
  show the result.
- **No annotation in the image.** Record a **region** (`selector`, and `box` `[x, y, w, h]`
  in the PNG's pixels when you can measure it) and a one-line **caption**; the renderer draws
  the box.
- Console dump: `assets/smoke/S<n>-console.log` (errors only, no tokens).
- Video: only when the caller says `with video` (`playwright-cli video-start` / `video-stop`
  around the failed scenario); list it in `videos` with its `scenario`.

Entry shape: `{"file": "assets/smoke/S4-loop.png", "region": {"selector": "body", "box": null}, "caption": "Page keeps reloading"}`.
Paths are relative to the result file.

**Also noticed** (level `full` only): things on the screens the scenarios already visit that
a user would find wrong or confusing and that no scenario checks. Describe the screen, not a
cause. Max 5, each `{id: "N1", note, where, evidence}` with a screenshot. They never change a
status, the counts or the verdict. If a scenario covers it, it is a `fail`, not a note.

### 7 — Finalize and check

```sh
smoke-test-runner/scripts/result.py finalize <result.json>
```

It sets `counts`, `verdict`, `summary` and `finished`, then validates the file against the
scenario file. Fix every `ERROR` and run it again until `OK`. Do not set the verdict by hand.

Verdict: `blocked` when preflight stopped; else `fail` when any scenario fails; else
`blocked` when any is blocked; else `pass` (`skipped` and `known` allowed).

### 8 — Report and clean up

- One line: verdict + counts + result path (+ `N noticed` when `also_noticed` is not empty),
  and each declined AC from the file.
- **HTML report only on request** (D30) — it can be rendered later without a re-run:
  `smoke-test-runner/scripts/render-report.py <result.json | dir> [--link <ticket url>]`
  → `<base>-smoke-report.html` next to the result.
- Sessions: keep them (reuse). With `reap`, or for a headed (manual) session the caller does
  not need: `drive-browser/scripts/kill-playwright-browsers.sh <session…>` — only the
  sessions this run opened.

## The result file (format 1, D32)

`<task>-<slug>-smoke-result.json` in the output dir.

```json
{
  "format": 1,
  "id": "FNA-15986-smoke",
  "scenarios_file": "FNA-15986-platform-profiles-testing-smoke-scenarios.json",
  "verdict": "pass|fail|blocked",
  "summary": "fail — 14 pass, 2 fail, 1 blocked, 3 skipped",
  "preflight": { "status": "OK", "message": null, "fix": null },
  "target": { "name": "dev1", "origin": "https://dev1.example.com" },
  "environment": { "profiles": ["…"], "profiles_expected": ["…"], "build": "main.3f9c2a.js",
                   "identity": { "admin": { "permissions": ["PERM_…"], "roles": ["ROLE_…"] } } },
  "auth": { "admin": "LOGGED_IN", "user": "REUSED" },
  "evidence_level": "fail",
  "counts": { "pass": 14, "fail": 2, "blocked": 1, "skipped": 3, "known": 0 },
  "scenarios": [
    { "id": "S4", "title": "…", "actor": "user", "url": "https://dev1.example.com/workspaces",
      "covers": ["AC-3"], "status": "fail", "expected": "…", "actual": "…",
      "failure": { "step": 2, "step_text": "Reload the page.", "selector": null,
                   "url": "https://dev1.example.com/login/callback",
                   "console": ["ERROR 401 /rest/user/current (x60)"],
                   "requests": [ { "method": "GET", "path": "/rest/user/current", "status": 401, "count": 60 } ] },
      "evidence": [ { "file": "assets/smoke/S4-reload-loop.png",
                      "region": { "selector": "body", "box": null }, "caption": "Page keeps reloading" } ] },
    { "id": "S9", "title": "…", "actor": "admin", "status": "skipped",
      "reason": "needs a delete — asked, not confirmed (D18)" },
    { "id": "S10", "title": "…", "actor": "admin", "role": "admin",
      "permissions": { "PERM_USER_INVITE": true }, "status": "pass", "expected": "…", "actual": "…",
      "role_note": "role admin usually has PERM_USER_INVITE; admin on dev1 lacks it live — judged by the permissions (button hidden); AC-1 not proven with this actor" }
  ],
  "declined_ac": [ { "id": "AC-4", "reason": "needs email" } ],
  "created": [ { "what": "user", "name": "agent-u-20261210a", "url": "https://dev1.example.com/users" } ],
  "also_noticed": [],
  "live_fallbacks": ["S1: \"Invite users\" resolved live (not in the app-map)"],
  "videos": [],
  "started": "2026-12-10T09:40:00Z",
  "finished": "2026-12-10T09:52:00Z"
}
```

- `preflight.status` on a stop: `NO_PROJECT`, `BAD_CONFIG`, `NO_SERVER`, `NO_CREDS`,
  `UNREACHABLE`, `PROFILE_MISMATCH`, `LOGIN_REFUSED`, `LOGIN_FAILED`, with `message` and one
  `fix` line.
- `declined_ac` is the scenario file's list, copied unchanged.
- `environment.build`: only when the project says how to read it.
- `environment.identity`, scenario `role` / `permissions` (copied by `init`) and `role_note`:
  optional (D37); the format stays 1. `finalize` warns when a scenario's `permissions` differ
  from its actor's live permissions and it has no `role_note`.
- Callers may add top-level keys (for example `tree`); consumers ignore unknown keys.

## Rules

- Never edit the scenario file; never fix code, ship, push or edit trackers.
- Follow the D18 safety rule; log everything you create.
- Never type, print or read a password; only `login.py` logs in.
- Every `fail` / `blocked` has a `failure` object; every `blocked` / `skipped` has a `reason`.
- Judge by the live permissions, not by the actor name or the role (D37); note every difference.
- `result.py finalize` must print `OK` before you report.
- **Autonomous until unsure.** Run the whole set without prompting; stop only on a stop code,
  a D18 question, or a real ambiguity.
