---
name: smoke-test-builder
description: Turn acceptance criteria (a spec, a ticket, an AC list) — or, as a fallback, a diff — into a smoke scenario file (`<task>-<slug>-smoke-scenarios.json`, format 1) that `smoke-test-runner` executes. Reads the project's `.test-browser/` (project.toml, app-maps, test-data.md on demand) and the server list with its actors; picks a target and an actor per scenario; accounts for every AC (covered or declined with a reason); validates the file with a stdlib script. No browser, no run, no verdict. Use before a browser verify run, or when you need reviewable scenarios for a ticket.
effort: high
---

# Smoke-test builder

Builds the **scenario file** — the input of `smoke-test-runner`. It decides *what to test*
and *as whom*; it never opens a browser and never judges a result. A person reviews the
file before the run (D5): scenarios are cheap to fix on paper and expensive in a browser.

**Announce at start:** "I'm using the smoke-test-builder skill."

## Boundary (defend it)

- **Write the scenario file only.** No browser, no run, no verdict, no code changes, no
  tracker writes. One exception: `drive-browser`'s `login.py` to read an actor's live
  permissions when none are cached (it opens only the start route).
- **No project facts in this skill.** Routes, roles, sandbox rules and test data come from
  the project's `.test-browser/`; servers and actors from `servers.toml`.
- **Never read `credentials.toml`.** Actors come from `servers.toml [<server>.actors]`. An actor
  is an account name; what it can do is read live (D37).

## Inputs

- **AC source** (one): the spec's *Acceptance Criteria* (`<task>-<slug>-spec.md`), ticket
  text, or an AC list the caller gives. Fallback for ad-hoc runs: a diff.
- **Target hint** (optional): a server name or URL. Default: the first server with
  `writes = true` when a scenario writes, else the server the caller names; ask when none fits.
- **Output dir** (optional): the task dir; default `.test-browser/.temp/<run-id>/`.
- **Task seeds** (optional): the proposal's *Verification targets*, the discovery file's
  *Targets → Used*, *Edge states today* and *Conflicts*.

## Context to read

1. `~/.claude/skills/drive-browser/scripts/tbcontext.py --target <hint>` — one JSON with the
   project id, apps → app-maps, `[profiles]`, `identity` (the project's `[identity]`, or null),
   every server (origin, `writes`, `login`, actors), and `target.identity`: the cached **live
   permissions** (and roles) per actor. On a stop code, report it with its fix line and stop (D9).
2. **Live permissions** (when `identity` is not null): for each actor you may pick that has no
   entry in `target.identity`, read it once:
   `drive-browser/scripts/login.py <id>-<server>-<actor> --server <t> --actor <actor> --json`
   → its `identity` (also cached). Two outcomes, two rules:
   - **A login stop** (any status but `REUSED` / `LOGGED_IN`: `NO_CREDS`, `REFUSED`,
     `LOGIN_FAILED`, `MANUAL_NEEDED`, `UNREACHABLE`, `BAD_CONFIG`, …) → do **not** pick that
     actor: the runner cannot use it either (D9). Pick another actor that covers the scenario;
     none → stop and report the code and its fix line to the person. Do not retry the login.
   - **Logged in, but `permissions: null`** → the actor is usable; name it in your summary ("live
     permissions of <actor> unknown") and pick by the Roles table only.
3. The **app-map** of each app the AC touch: routes, load landmarks, the Profiles table, the
   **Roles** table (role → usual permissions → what the user sees), the **Permissions** table
   (`PERM_*` → pages and actions it unlocks), sandbox and write rules, cross-app lines, the
   file → route table.
4. `test-data.md` — **only** when a scenario needs data (D13): its *Rules*, *Find* catalog,
   *Create* recipes, *Naming and cleanup*.

## Build the scenarios

1. **One AC at a time.** Decide whether the AC is **observable in the UI**. If yes, write one
   or more scenarios that prove it: behaviour-level `steps`, an `expected` a reader can check
   on screen, a `route` from the app-map. `drive-browser` resolves selectors live; write no
   selectors unless the app-map names them.
2. **Every scenario cites the AC it covers** (`covers`). One AC may need several scenarios;
   one scenario may cover several AC.
3. **Role and actor per scenario** (D36, D37). Write the scenario in **role terms**: `role` = a
   role of the app-map's Roles table, `expected` = what that role sees ("an admin sees …").
   Set `permissions` to the `PERM_*` the expected result depends on (Permissions table):
   `true` = the role has it, `false` = it does not (a negative check, "a viewer cannot see X").
   Then pick an **actor whose live permissions cover the scenario**: every `true` permission is
   in its live set, every `false` one is not. Do not trust the actor's name or its
   `servers.toml` description. No actor covers it → decline the AC with "needs an actor with
   <PERM_…> (role <role>) on <server>". Live permissions unknown → pick by the Roles table and
   say so in your summary.
4. **Follow cross-app effects.** Where the app-map says an action has an effect in another app,
   add a scenario under the **same AC** that checks the other side (title suffix
   `(cross-app)`). Never invent an AC. A cross-app surface that no AC relates to: name it in
   your summary to the person (not in the file).
5. **Profiles.** When the AC depend on server profiles (app-map Profiles table), set the file's
   `profiles` to only the profiles the AC depend on; the runner stops when one of them is not
   live (extra live profiles are fine). A scenario that needs another server holds its own
   `target` (+ `profiles`).
6. **Test data.** Reference a `test-data.md` recipe or catalog item in the steps ("Open the
   workspace from *Find → agent workspaces*"). Created objects carry the run id and the
   project's prefix (for example `agent-`), as `test-data.md` says.
7. **Safe operations only** (D8, D14, D18). The runner changes only what the run created, so a
   scenario edits only an object it creates first (a copy from a `test-data.md` *Create*
   recipe, named with the run id). Existing data — the sandbox and `agent-` objects included —
   is read-only: open it, look at it, never save a change to it. An edit with no *Create* recipe
   → decline "needs an edit; no recipe to create a copy to edit". **Soft delete, disable and
   delete are not safe**: by default the scenario only checks that the control is visible and
   clickable — do not press it. A step that needs an email, an SMS or another out-of-band system
   → decline the AC. A scenario that must write runs on a server with `writes = true`; none →
   decline "needs a write; no server with writes = true".
8. **Never create, invite, edit or delete users (accounts)** — on any server, and never change an
   account's roles or permissions. Scenarios use the existing test accounts (`servers.toml`
   actors) only. An AC that needs a new, invited, changed or removed account → decline it
   "needs a user account change — agents never create, invite, edit or delete users".
9. **Account for every AC.** An AC you do not turn into a scenario goes to `declined_ac` with
   a one-line reason ("store-level logic, no UI surface — expect unit coverage", "needs
   email"). An AC that is observable but whose UI seems missing is **not** declined: write
   the scenario — it will fail, which is the point.
10. **Every AC declined** → write the file with `"scenarios": []` and every AC in
   `declined_ac` (an all-declined record). The validator accepts it ("all AC declined, nothing
   to run"); the runner does not run it and writes no result, so it never yields a browser
   verdict. Say so in your report.

### From a diff (fallback, no AC)

`git diff` (branch / staged / PR, as the caller says) → changed files → routes via the
app-map's file → route table (missing table: say so, use the obvious routes + the home
page) → scenarios for the changed routes' success criteria and the obvious regressions.
`source` = "diff <base>..<head>"; no `covers`, no `declined_ac`.

## Output — the scenario file (format 1, D17)

`<task>-<slug>-smoke-scenarios.json` in the output dir (ad-hoc: `<id>-smoke-scenarios.json`):

```json
{
  "format": 1,
  "id": "FNA-15986-smoke",
  "source": "FNA-15986 spec AC-1..AC-6",
  "target": "dev1",
  "profiles": ["sso-stateless", "embedded-auth-server"],
  "scenarios": [
    { "id": "S1", "title": "Invite users button is shown on embedded",
      "actor": "admin", "route": "/users", "covers": ["AC-1"],
      "role": "admin", "permissions": { "PERM_USER_INVITE": true },
      "steps": ["Open Admin → Users."],
      "expected": "An admin sees the \"Invite users\" button." }
  ],
  "declined_ac": [ { "id": "AC-4", "reason": "needs email" } ]
}
```

- `target`: a `servers.toml` name (or a URL). The runner's `--target` overrides it.
- `actor`: the account key — `admin` on `dev1` → `[dev1.admin]`.
- `role`: the Roles-table role the scenario is written for; `permissions`: `{"PERM_X": true|false}`,
  the permissions the expected result depends on. The runner compares them with the actor's live
  permissions and judges by the live ones (D37).
- `covers`, `profiles`, `source`, `declined_ac`, `role`, `permissions`, per-scenario `target` /
  `profiles`: optional. `scenarios` may be empty only when `declined_ac` holds every AC.
- Ids `S1`, `S2`, … in order. Unknown keys are invalid.

Then validate — fix every `ERROR` and re-run until `OK`:

```sh
~/.claude/skills/smoke-test-builder/scripts/validate-scenarios.py <file> --context
```

`--context` warns when a target is not in `servers.toml`, an actor is not listed under
`[<server>.actors]`, or (project with `[identity]`) an actor's cached live permissions do not
cover a scenario's `permissions` or are not cached. Resolve each warning or name it in your
summary.

## Finish

Report: the file path, `N scenarios, M declined`, the target and actors (with "live permissions
unknown" where so), the declined AC
with reasons, any uncovered cross-app surface, and the validator line. Then stop — the
person (or the caller) reviews the file, then runs `smoke-test-runner`. Re-running the
builder rewrites the file; the runner never edits it.

## Rules

- Never open a browser or read `credentials.toml`.
- Account for every AC — covered or declined with a reason.
- Safe operations by default; no delete, disable or soft delete steps (D14); edits only on
  objects the scenario creates (D18).
- Never create, invite, edit or delete users (accounts); decline an AC that needs it.
- The file must pass `validate-scenarios.py` before you report it.
