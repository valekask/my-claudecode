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

- **Write the scenario file only.** No browser, no login, no run, no verdict, no code
  changes, no tracker writes.
- **No project facts in this skill.** Routes, roles, sandbox rules and test data come from
  the project's `.test-browser/`; servers and actors from `servers.toml`.
- **Never read `credentials.toml`.** Actors come from `servers.toml [<server>.actors]`.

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
   project id, apps → app-maps, `[profiles]`, every server (origin, `writes`, `login`,
   actors). On a stop code, report it with its fix line and stop (D9).
2. The **app-map** of each app the AC touch: routes, load landmarks, the Profiles table,
   sandbox and write rules, "Roles and permissions", cross-app lines, the file → route table.
3. `test-data.md` — **only** when a scenario needs data (D13): its *Rules*, *Find* catalog,
   *Create* recipes, *Naming and cleanup*.

## Build the scenarios

1. **One AC at a time.** Decide whether the AC is **observable in the UI**. If yes, write one
   or more scenarios that prove it: behaviour-level `steps`, an `expected` a reader can check
   on screen, a `route` from the app-map. `drive-browser` resolves selectors live; write no
   selectors unless the app-map names them.
2. **Every scenario cites the AC it covers** (`covers`). One AC may need several scenarios;
   one scenario may cover several AC.
3. **Actor per scenario** (D36): read the target's actors (role in words) and the app-map's
   *Roles and permissions*; pick the actor whose role can do the steps. A negative check
   ("a viewer cannot see X") uses the weaker actor. No suitable actor → decline the AC with
   "needs an actor with role <role> on <server>".
4. **Follow cross-app effects.** Where the app-map says an action has an effect in another app,
   add a scenario under the **same AC** that checks the other side (title suffix
   `(cross-app)`). Never invent an AC. A cross-app surface that no AC relates to: name it in
   your summary to the person (not in the file).
5. **Profiles.** When the AC depend on server profiles (app-map Profiles table), set the file's
   `profiles` to only the profiles the AC depend on; the runner stops when one of them is not
   live (extra live profiles are fine). A scenario that needs another server holds its own
   `target` (+ `profiles`).
6. **Test data.** Reference a `test-data.md` recipe or catalog item in the steps ("Use a user
   from *Find → agent users*"). Created objects carry the run id and the project's prefix
   (for example `agent-`), as `test-data.md` says.
7. **Safe operations only** (D8, D14). Editing data the run created, or the project's
   sandbox data, is fine. **Soft delete, disable and delete are not**: by default the
   scenario only checks that the control is visible and clickable — do not press it. A
   step that needs an email, an SMS or another out-of-band system → decline the AC.
   A scenario that must write runs on a server with `writes = true`; none → decline
   "needs a write; no server with writes = true".
8. **Account for every AC.** An AC you do not turn into a scenario goes to `declined_ac` with
   a one-line reason ("store-level logic, no UI surface — expect unit coverage", "needs
   email"). An AC that is observable but whose UI seems missing is **not** declined: write
   the scenario — it will fail, which is the point.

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
      "steps": ["Open Admin → Users."],
      "expected": "The \"Invite users\" button is shown." }
  ],
  "declined_ac": [ { "id": "AC-4", "reason": "needs email" } ]
}
```

- `target`: a `servers.toml` name (or a URL). The runner's `--target` overrides it.
- `actor`: the account key — `admin` on `dev1` → `[dev1.admin]`.
- `covers`, `profiles`, `source`, `declined_ac`, per-scenario `target` / `profiles`: optional.
- Ids `S1`, `S2`, … in order. Unknown keys are invalid.

Then validate — fix every `ERROR` and re-run until `OK`:

```sh
~/.claude/skills/smoke-test-builder/scripts/validate-scenarios.py <file> --context
```

`--context` warns when a target is not in `servers.toml` or an actor is not listed under
`[<server>.actors]`. Resolve each warning or name it in your summary.

## Finish

Report: the file path, `N scenarios, M declined`, the target and actors, the declined AC
with reasons, any uncovered cross-app surface, and the validator line. Then stop — the
person (or the caller) reviews the file, then runs `smoke-test-runner`. Re-running the
builder rewrites the file; the runner never edits it.

## Rules

- Never open a browser or read `credentials.toml`.
- Account for every AC — covered or declined with a reason.
- Safe operations by default; no delete, disable or soft delete steps (D14).
- The file must pass `validate-scenarios.py` before you report it.
