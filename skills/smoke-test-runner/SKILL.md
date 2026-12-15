---
name: smoke-test-runner
description: Run a smoke scenario file (`<task>-<slug>-smoke-scenarios.json`, from `smoke-test-builder`) in a real browser and write a machine-readable result json (format 1) with a pass/fail/blocked verdict, a failure object for every failed or blocked scenario, and evidence at the chosen level (`--evidence none|fail|full`). Drives the browser via `drive-browser` (preflight, login per actor, navigation). Renders an HTML report only on request. Verify-and-report ONLY — never edits the scenario file, fixes code, ships, or updates trackers. Use at a verify gate or standalone.
model: sonnet
effort: medium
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

- **Never create, invite, edit or delete users (accounts)** — on any server, writable or not,
  with or without the run prefix, whatever the project's docs allow, and never change an
  account's roles or permissions. Use the existing test accounts. A scenario that needs it is `skipped`,
  reason "needs a user account change — agents never create, invite, edit or delete users". This
  rule has no "yes" that unlocks it.
- Soft delete, disable and delete: by default only check that the control is **visible and
  clickable** — do not press it (D14). Pressing it needs the person's "yes" in this session,
  and only on an object this run created. No "yes" → the scenario is `skipped`, reason
  "needs a delete — asked, not confirmed (D18)".
- Write only on a server the server list (`.test-browser/README.md` says where it is) marks as
  writable. On any other server, stay read-only; a scenario that must write is `skipped`, reason "server is read-only".
- Change only objects this run created. Existing data — the project's sandbox and `agent-`
  objects included — is read-only; a scenario that edits data works on a copy it creates first.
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
| `--target <host|url>` | the file's `target` |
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

`OK … 0 scenarios … all AC declined, nothing to run` → do not run and write no result file:
report "nothing to run — every AC declined" with each declined AC and its reason, and stop. No
result means no browser verdict, so nothing downstream can read it as a pass.

### 2 — Result skeleton

```sh
smoke-test-runner/scripts/result.py init <scenarios.json> --out <dir> --target <t> --evidence <level>
```

Every scenario starts as `blocked` / "not run". You fill in each one you run. `init` copies a
scenario's own `target` into its row and records the scenario file's fingerprint
(`scenarios_sha256`); do not edit `title`, `actor`, `expected`, `covers`, `role`, `permissions`
or `target` in a row — `finalize` rejects a result that differs from the reviewed scenarios.

Read `.test-browser/README.md`, `project.md` and the server list now: each target's URL, whether
it allows writes, form or manual login, the start page and the logged-in marker, and where to read
profiles and permissions.

### 3 — Preflight (D15)

Group the scenarios by **effective target** (a scenario's own `target`, else `<t>`) and run one
preflight per group, with only that group's actors (none for a manual-login server):

```sh
drive-browser/scripts/preflight.py --url <the target's URL> --actors <actors of that group> --json
```

A target that is not in the server list is a stop too: `NO_SERVER`, fix "add it to the server list
(<where README.md says>), or pick a listed target". On a stop (`status` ≠ `OK`) in any group:
`result.py init … --preflight <the json>` (every scenario `blocked`, reason "preflight"), then step 7.
Never work around a stop.

### 4 — Log in, one session per actor; read what the run depends on

```sh
drive-browser/scripts/login.py <project>-<host>-<actor> --url <start page on that target> --actor <actor> [--ready <marker>] --json
```

The start page and the marker come from `project.md`; add `--manual` (no `--actor`) for a
manual-login server. **Actor key** in `auth` and `environment.identity`: `<actor>` on the run's
target, `<target>.<actor>` for a scenario with its own target (`"dev3.example.com.admin"`) — the
same actor name on two servers is two accounts.

Record each outcome in `auth` (`{"admin": "LOGGED_IN", "dev3.example.com.admin": "REUSED"}`) — every
actor a scenario runs with needs `REUSED` / `LOGGED_IN` there. Anything else is a stop: re-init with
`--preflight <login json>` (`REFUSED` → `LOGIN_REFUSED`, others → `LOGIN_FAILED`) and go to step 7.
Do not call `login.py` again for that account in this run (the script allows 2 submits anyway).

Then read, in each session, where `project.md` says (drive-browser → *Profiles and permissions*):

- **Profiles** of each target the file expects profiles for: record them in
  `environment.profiles.<target>` (`{"dev1.example.com": ["sso-stateless", …]}`). An expected profile
  that is not live is a stop with `PROFILE_MISMATCH` (live vs expected in the message); extra live
  profiles are fine. Not readable → also a `PROFILE_MISMATCH` stop, "expected profiles could not be
  verified: <why>" — never run on unverified profiles.
- **Permissions** (and roles, when `project.md` says where) of each actor: record them in
  `environment.identity.<actor key>` (`{"permissions": [...], "roles": [...]}`). Not readable →
  `{"permissions": null, "error": "<why>"}` and go on; it is never a stop.

### 5 — Run each scenario

In the actor's session, through `drive-browser`:

- Open origin + `route`; wait for the page's load landmark (app-map). Record the full `url`
  you tested — **without** a query string that carries a code, a token or a state.
- Do the `steps`; a selector the app-map does not have is resolved live and noted in
  `live_fallbacks` (never rewrite the app-map).
- **Role vs live permissions** (a scenario with `role`, when the actor's permissions were read):
  compare the actor's live permissions with the **usual set** of that role (`project.md` *Roles*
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
  tokens: no query string anywhere in a failure (a hash route's included), and cut a code, token,
  state or bearer out of a console line before you save it. No other keys in `failure`. (`finalize`
  removes what slips through and warns.)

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

It sets `counts`, `verdict`, `summary` and `finished`, removes query strings and secret-like
values from the failure details, validates the result against the scenario file (which must exist
next to it, as `scenarios_file` names it, pass `validate-scenarios.py` and keep its fingerprint),
and only then writes it. An invalid result is written with verdict `blocked` ("blocked — invalid result …"), so a stale
or wrong `pass` never stays on disk. Fix every `ERROR` and run it again until `OK`. Do not set the
verdict by hand.

Verdict: `blocked` when preflight stopped or there are no scenarios; else `fail` when any
scenario fails; else `blocked` when any is blocked; else `pass` (`skipped` and `known` allowed).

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
  "scenarios_sha256": "3f1c…",
  "verdict": "pass|fail|blocked",
  "summary": "fail — 14 pass, 2 fail, 1 blocked, 3 skipped",
  "preflight": { "status": "OK", "message": null, "fix": null },
  "target": { "name": "dev1.example.com", "origin": "https://dev1.example.com" },
  "environment": { "profiles": { "dev1.example.com": ["…"] }, "build": "main.3f9c2a.js",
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
  "created": [ { "what": "workspace", "name": "agent-ws-20261210a", "url": "https://dev1.example.com/workspaces" } ],
  "also_noticed": [],
  "live_fallbacks": ["S1: \"Invite users\" resolved live (not in the app-map)"],
  "videos": [],
  "started": "2026-12-10T09:40:00Z",
  "finished": "2026-12-10T09:52:00Z"
}
```

- `preflight.status` on a stop: `NO_PROJECT`, `BAD_CONFIG`, `NO_SERVER`, `NO_CREDS`,
  `UNREACHABLE`, `PROFILE_MISMATCH`, `LOGIN_REFUSED`, `LOGIN_FAILED`, with `message` and one
  `fix` line. `NO_PROJECT`, `NO_SERVER` and `PROFILE_MISMATCH` are the agent's own stops (no
  `.test-browser/`, a target not in the server list, profiles not live).
- `declined_ac` is the scenario file's list, copied unchanged.
- `scenarios_sha256`: written by `init`, required; `validate` stops when the scenario file changed
  after the run started (a regenerated file may reuse the ids with another meaning).
- A scenario with its own `target` keeps it in its row; its actor key is `<target>.<actor>`.
- `environment.profiles` / `environment.identity`: what you observed in the app (step 4).
  `validate` requires the profiles the scenario file expects, per target, for every scenario that
  ran. `environment.build`: only when the project says how to read it.
- Scenario `role` / `permissions` (copied by `init`) and `role_note`: optional; the format stays 1.
  `finalize` warns when a scenario's `permissions` differ from its actor's live permissions and it
  has no `role_note`.
- Callers may add top-level keys (for example `tree`); consumers ignore unknown keys.

## Rules

- Never edit the scenario file; never fix code, ship, push or edit trackers.
- Follow the D18 safety rule; log everything you create.
- Never type, print or read a password; only `login.py` logs in.
- Never create, invite, edit or delete users (accounts); change only objects this run created.
- Every `fail` / `blocked` has a `failure` object; every `blocked` / `skipped` has a `reason`.
- Judge by the live permissions, not by the actor name or the role; note every difference.
- `result.py finalize` must print `OK` before you report.
- **Autonomous until unsure.** Run the whole set without prompting; stop only on a stop code,
  a D18 question, or a real ambiguity.
