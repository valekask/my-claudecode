---
name: drive-browser
description: Drive a real web app in a browser — open pages, read the accessibility tree, click/fill/select, capture screenshots + console, reusing a persistent authenticated session per server + actor to minimise logins. The mechanical primitive for browser interaction; it carries no scenarios, no verdict, and no git/diff knowledge. Project facts come from the project's `.test-browser/` dir (project.toml, app-maps); servers and per-server credentials come from `~/.config/test-browser/<project-id>/`. Runs the preflight and the login (`login.py` — the agent never sees a password), and after a login reads the account's live permissions (and roles) when the project's `[identity]` says where. Reused by `smoke-test-runner` (scenario verification), `discover` (current behaviour) and `review-evidence` (reproducing findings). Use when you need to operate a running app in a browser, or as the driving layer another skill calls.
---

# Drive-browser

The **browser-driving primitive**: it knows *how to operate a running web app* —
preflight, log in, navigate, observe the DOM/accessibility tree, interact, capture
evidence — and keeps one authenticated session per server + actor so repeated runs
don't re-login. It is **context-driven, not app-coded**: everything specific to a
project lives in the project's `.test-browser/` dir and in the user-level files.

It does **one** thing — drive and observe. It does **not** own test scenarios, a
pass/fail verdict, diff scoping, or code changes. Those belong to its callers:
**`smoke-test-runner`** (run a scenario file → result json), **`discover`** (observe
current behaviour, via its behaviour-checker subagent) and **`review-evidence`**
(reproduce review findings).

**Announce at start:** "I'm using the drive-browser skill."

Scripts live in this skill's `scripts/` dir (deployed: `~/.claude/skills/drive-browser/scripts/`).
All are Python stdlib (3.11+) or bash. Each stop prints a reason code and **one `fix:` line**.

## Driver

Browser automation is the **Playwright CLI** (`playwright-cli`) via Bash, no MCP. Key
commands: `open/goto/click/fill/type`, `snapshot` (accessibility tree → refs like
`e12`), `console`, `requests`, `screenshot`, `-s=<session>` (named sessions),
`--raw` (result only, no snapshot section).

**Selector preference:** ARIA **role + accessible name** first
(`role=textbox[name="…"]`) — theme-proof and stable. Then `data-testid`; then
developer-authored semantic classes; structural CSS last. Avoid framework-generated
attributes / auto-ids (`_ngcontent-*`, `mat-*-N`, `cdk-overlay-*`).

**`fill` is not secret-safe.** `playwright-cli fill` echoes its value on stdout, puts it in
`ps`, and later snapshots (`.playwright-cli/page-*.yml`, `snapshot` output) show a filled
password field's value. So **never fill a password with `fill`** — only `login.py` enters
passwords (through a short-lived 0600 `run-code` file, and it clears a refused field).

## Context — three layers

| Layer | Where | Holds | Who reads it |
|---|---|---|---|
| **project** (committed) | `<repo>/.test-browser/` | `project.toml`, app-maps, `test-data.md`, `README.md` | scripts read `project.toml`; agents read the rest |
| **external** (not secret) | `~/.config/test-browser/<id>/servers.toml` | servers: `origin`, `writes`, `login = "manual"`, `[<server>.actors]` (account names only) | scripts and agents |
| **personal** (secret) | `~/.config/test-browser/<id>/credentials.toml` (chmod 600) | `[<server>.<actor>] login, password` | **`login.py` only** |

`<id>` = `id` in `project.toml`.

```
<repo>/.test-browser/
├── README.md            # committed — the apps, how to open them, the setup step + empty templates
├── project.toml         # committed — values scripts need; no secrets, no servers
├── app-map.md           # committed — routes, selectors, load landmarks, Profiles, Roles + Permissions tables, sandbox + write rules, file → route
├── app-map-<app>.md     # committed, optional — another app in this repo
├── test-data.md         # committed, optional — loaded on demand only
└── .temp/               # git-ignored — run output, login attempt counter
```

Root `.gitignore` of the project: `.test-browser/.temp/` and `.playwright-cli/`.

`project.toml` (all sections but `id` optional):

```toml
id = "fna-ui"                       # → ~/.config/test-browser/fna-ui/

[apps.platform]                     # which app-map for which URL (longest `match` wins)
map = "app-map.md"
match = "/"
[apps.dashboard]
map = "app-map-dashboard.md"
match = "/ca2/"

[profiles]                          # where the live profiles are read (GET <origin><source>)
source = "/rest/environment"
field  = "profiles"

[login]
start = "/workspaces"               # a PROTECTED route — opening it forces the login
ready = 'role=button[name="User menu"]'   # visible only when logged in (recommended)
# user = "…"  pass = "…"  submit = "…"     # only if the generic form fill fails

[identity]                          # the account's live permissions, read after a login (D37)
source       = "/userinfo/"         # endpoint, fetched in the logged-in page
permissions  = "permissions"        # field path (dotted) of the permissions list
login        = "username"           # optional: field path of the login name (fills {login})
roles_source = "/rest/settings/application/{login}"   # optional: endpoint with the role names
roles        = "roles"              # optional: field path of the role list (roles_source, else source)
# auth  = "auto"                    # auto (default): plain fetch, then the page's bearer token on 401/403
#                                   # | cookie | bearer
# token = "localStorage.access_token"   # where the page keeps the bearer token (default)

[local]                             # how to open the app on this machine
serve = "npx nx serve fna-ui --port {port}"
ready = "Compiled successfully"
needs = "backend on http://localhost:8080"
```

User level (templates for the person; never write `credentials.toml` yourself):

```toml
# ~/.config/test-browser/<id>/servers.toml — no secrets; read-only unless writes = true
# (writes is a TOML boolean: true / false without quotes; anything else is BAD_CONFIG)
[dev1]
origin = "https://dev1.example.com"
writes = true
[dev1.actors]                       # actor = account name; what it can do is read live (D37). No secrets
admin = "agent admin account"
[dev3]
origin = "https://dev3.example.com"
login = "manual"                    # a person logs in once in a headed window
[local]
origin = "http://localhost:4200"

# ~/.config/test-browser/<id>/credentials.toml — chmod 600; never shared
[dev1.admin]
login = "…"
password = "…"
```

### Never open `credentials.toml`

Do not read, cat, grep, copy or print `credentials.toml` or a legacy `.env.local`. Do not
`source` them. Ask `login.py --check` whether a section exists. To change a credential,
tell the person which section to edit.

### Discovery

Run `scripts/tbcontext.py` (optionally `--target <server|url>`, `--url <url>`) from the
project dir. It walks up from the current dir to the git top-level for `.test-browser/`
and prints one JSON object with the non-secret context: project id, apps and their maps,
`[login]`, `[local]`, `[profiles]`, every server (origin, `writes`, `login`, actors), the
resolved target, and warnings (unknown keys, missing map files).

- **`project.toml` found** → project mode (above).
- **No `project.toml`, but a legacy `.env.local`** → legacy mode (one user per project; ILO
  until it moves). Chain: `.test-browser/.env.local`, then the **main working tree's**
  `.test-browser/.env.local` (a worktree has no copy of the ignored file). `login.py` reads
  it; the agent does not.
- **Nothing** → `NO_PROJECT` — offer the cold scaffold; do not guess a base URL.

## Preflight (first step of every run)

```sh
scripts/preflight.py --target <server|url> [--actors admin,user] [--profiles a,b] [--json]
```

Only these stops (D15); the first failure stops the run with one fix line (D9):

| Code | Means |
|---|---|
| `NO_PROJECT` / `BAD_CONFIG` | no or invalid `.test-browser/project.toml` / TOML file (a wrong type — `login = "manual"` at the top level, `writes = "false"` — is `BAD_CONFIG` too); or profiles are expected but `project.toml` has no `[profiles]` source to verify them |
| `NO_SERVER` | the target is not in `servers.toml` (or the file is missing) |
| `NO_CREDS` | an actor has no `[<server>.<actor>]` login + password (placeholder `CHANGE_ME` counts as missing) |
| `UNREACHABLE` | the origin gives no HTTP answer; for a local server (`local`, `local-*`, or a `localhost` origin), the fix line is the `[local] serve` command with `{port}` = the origin's port |
| `PROFILE_MISMATCH` | an expected profile is not live (a subset check: extra live profiles are fine) |

A `login = "manual"` server needs no credentials. Profiles that need a login to read are a
**note**, not a stop: read them in the logged-in session —
`playwright-cli -s=<session> --raw eval "async () => (await (await fetch('<source>')).json())['<field>']"`.
No identity gate, no role or version checks: the live identity is read after the login
(below) and is never a stop.

On a stop: report the code, the message and the fix line to the caller, and **stop**. Never
work around a missing server or credential.

## Login (reuse-or-login)

```sh
scripts/login.py <session> --server <server|url> --actor <actor> [--route /path | --url <deep link>] [--run <run-id>] [--json]
```

- **Session name** = `<id>-<server>-<actor>` (for example `fna-ui-dev1-admin`), so each
  account keeps its own session and reuses it.
- `--url <deep link>` (a path, a query or a hash route such as `http://localhost:4201/#/ws/x`)
  opens that page instead of the route, also after a fresh login; `--route` wins over it. The
  URL must be on the `--server`'s origin — else `BAD_CONFIG` before any credential is read, so
  one server's credentials never reach another origin.
- It opens or reuses the session on `--route` (default `[login] start`), waits until the
  **full URL** stops changing, and decides: **logged in** = on the app host **and** no
  visible password field **and** not on a `…callback` page **and** the `ready` marker
  visible (when given). A page whose URL does not stop changing, or that cannot be probed, is
  **not** logged in (unless the `ready` marker is visible). After a login the start URL (route
  or deep link) is opened again when the page is not on it, and that final page must pass the
  same test, else `LOGIN_FAILED`. A stranded callback is recovered once (clear this origin's
  storage, one clean navigation); a silent token refresh is waited out once.
- Not logged in and a password field is visible → **generic form fill**: the visible
  password field + the visible text/email field of the same form, then Enter.
  `project.toml [login] user / pass / submit` override it. After a refusal or a fill / submit
  error the filled fields are cleared (the session is closed when that cannot be confirmed),
  and the login and the password are replaced by `***` in every message.
- Outcomes:

| Output | Exit | Then |
|---|---|---|
| `REUSED` / `LOGGED_IN` | 0 | go on (with the live identity, when `[identity]` is set) |
| `REFUSED` + the visible error text | 1 | stop: wrong login or password (the fix line names the section) |
| `LOGIN_FAILED` | 1 | stop: no form, two-step login, ready marker missing, or the attempt limit |
| `MANUAL_NEEDED` | 1 | stop: nobody logged in in the headed window in time |
| `UNREACHABLE` | 1 | stop: the browser could not open the start URL |
| `NO_*` / `BAD_CONFIG` | 2 | stop: context missing (no browser was opened) |

- **Max 2 form submits per account per run** (`--run`; default: today) without a success in
  between — a `LOGGED_IN` resets the count. The third call stops with `LOGIN_FAILED` (attempt
  limit). Do not retry in a loop. Use
  `--reset-attempts` **only** after the person says they fixed the credentials. The count is
  locked, so parallel logins of one account cannot pass the limit together; an unreadable
  counter file is a `LOGIN_FAILED` stop whose fix line names the file.
- **`login = "manual"`** (for example Game Warden): `login.py` opens a **headed** window and
  waits (default 300 s, `--manual-wait`) for the person to log in; later calls reuse the
  session. Call it with a Bash timeout above the wait. Never ask for a password in the chat.
- `--check` only reports whether the credentials exist (`OK` / `NO_CREDS`), with no browser.
- **Legacy:** `login.py <session> --url <app url>` (no `--actor`) takes the one legacy user.
  `scripts/auth.sh <session> <url>` is a **shim** with the old contract
  (`REUSED | LOGGED_IN | FAILED …`) for callers that are not moved yet; it is removed when ILO
  moves to `project.toml` (FNA-15478).
- **Why a live session, not token injection:** with OIDC authorization-code + PKCE and a
  nonce check, a restored profile or an injected bearer fails on bootstrap. A live session
  is the reliable reuse path.

## Identity (after login, D37)

When `project.toml` has `[identity]`, `login.py` reads the account's **live permissions** (and
**roles**, when `roles` is set) after every `REUSED` / `LOGGED_IN`, through the logged-in session —
not with credentials:

- A `fetch` **inside the page** of `source` (and `roles_source`, with `{login}` filled from the
  `login` field). `auth = "auto"`: a plain fetch first; on 401/403 the same call with
  `Authorization: Bearer <token>`, the token taken from the page's storage (`token`). The token, the
  login name and the rest of the answers stay in the page; only the two lists come out.
- Output: `identity: permissions=A,B roles=R` (text) or `"identity": {"permissions": [...],
  "roles": [...]}` (`--json`; `roles` only when configured). Not readable →
  `{"permissions": null, "error": "…"}`; roles not readable → the permissions plus
  `"error": "roles not read: …"`. **Never a stop** — a failed or hanging read (each fetch gives up
  after 10 s) is a note; the caller notes it and goes on.
- Cached per server + actor in `.test-browser/.temp/identity/<server>.<actor>.json`;
  `tbcontext.py --target <server>` shows the cached ones under `target.identity` (no browser).
- **Judge by permissions, not by the actor name or the role.** The role → permission mapping is
  configurable per server; the app-map's Roles table gives only the usual set.
- Never print or copy the token. A token in a URL, a log or an evidence file is a leak.

## Sessions and cleanup

- Headless `playwright-cli` sessions shut down by themselves after **one hour idle**. Keep
  the session between calls of one run — that is the reuse.
- Headed sessions (manual login) never time out. Leaked daemons show up as extra Chrome
  apps in the Dock. Reap by name when the caller is done, or on request:

  ```sh
  scripts/kill-playwright-browsers.sh --list                # show sessions
  scripts/kill-playwright-browsers.sh fna-ui-dev1-admin     # kill only these sessions
  ```

  It only signals processes with a Playwright marker, never a real Chrome. Never kill
  sessions you did not open; never `close-all`.

## App-map — the baseline UI model

- Read the app-map of the app whose `[apps.<name>] match` fits the target URL
  (`tbcontext.py --url <url>` names it). Load two maps only for a cross-app flow.
- It is a **user's mental model** — routes, chrome, selector patterns, load landmarks,
  terminology, Profiles table, Roles table (role → usual permissions → what the user sees),
  Permissions table (`PERM_*` → pages and actions it unlocks), sandbox and write rules — so you
  can infer new UI from patterns.
- **On a miss** (an element the map names won't resolve, or an unmapped screen): resolve it
  **live for this run only** via `snapshot`, note it as a **live fallback**; **do not rewrite
  the app-map.**
- **Branch-aware staleness:** on a feature branch a miss is expected; on the default branch a
  persistent miss means the map is stale → say "app-map looks out of date".
- `test-data.md`: read it **only** when a step needs test data (D13).

## Interacting (the loop callers drive through you)

- **Navigate:** origin + the app-map route; wait for the page's **load landmark**.
- **Observe:** `snapshot` for element refs; `console` / `requests` when the caller needs
  error or network evidence.
- **Act:** click/fill/select by the preferred selectors; on a miss, resolve live.
- **Capture:** `screenshot --filename=<path>` into the caller's output dir.
- **Annotated screenshot** (on request): copy `scripts/annotate.template.js` to a scratch path,
  fill its `CFG` (target, `kind` fail/warn/note, heading, expected, actual, output path), run
  `playwright-cli -s=<session> run-code --filename <copy>.js`.
- **Network evidence:** report only method, path (no query string), status and a count. Never
  copy headers, bodies, cookies, query strings or tokens (a query can carry `code=` / `token=`).
- **Human pause for unautomatable steps** (real OAuth consent, a payment provider, an emailed
  or SMS code): stop and ask the person to do that step, then continue. Never fake it.

## Missing or wrong context → stop with one fix line

Never guess. Report the code, what is missing, and one fix line, then stop. Examples:

- `NO_SERVER  no server 'dev2' in servers.toml (known: dev1, dev3)` /
  `fix: add [dev2] origin = "https://…" to ~/.config/test-browser/fna-ui/servers.toml`
- `NO_CREDS  [dev1.user] password is missing or a placeholder` /
  `fix: add [dev1.user] with login and password to ~/.config/test-browser/fna-ui/credentials.toml (chmod 600)`

## Cold scaffold (first run in a project)

When asked to set up `.test-browser/` for a project:

1. Create `.test-browser/`. Add `.test-browser/.temp/` and `.playwright-cli/` to the
   project's **root** `.gitignore` (not a nested one).
2. Ask for (or confirm) the **project id**, the **apps** and their URL prefixes, a
   **protected start route**, and a **`ready`** landmark. Write `project.toml`.
3. Crawl the seed routes of each app and distil `app-map.md` (+ `app-map-<app>.md` per extra
   app): routes + role/name selectors + a load landmark per page + sandbox/write rules + a
   file → route table stub.
4. Write `README.md`: what the apps are, how to open them, the setup step, and the two
   user-level templates above (empty values), what is git-ignored.
5. Tell the person to create `~/.config/test-browser/<id>/servers.toml` and
   `credentials.toml` (chmod 600) from the templates. **Do not create or fill
   `credentials.toml` yourself.** Then run `preflight.py` and `login.py` to prove the setup.

No scripts go into `.test-browser/` — it holds data only.

## Boundary (defend it)

- **Drive and observe only.** No scenario list, no pass/fail roll-up, no diff analysis, no
  code edits, no commits, no tracker writes.
- **Never see, print or type a password.** Only `login.py` handles it.
- **Read-mostly on the app-map:** live fallbacks for the current run only.

## Outputs

**Evidence**, not verdicts: screenshots, console/request summaries and live-fallback notes,
written into the **output dir the caller supplies** (default for ad-hoc use:
`<repo>/.test-browser/.temp/<run-id>/`). The caller composes them into its own report.
