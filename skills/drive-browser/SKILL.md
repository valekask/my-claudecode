---
name: drive-browser
description: Drive a real web app in a browser — open pages, read the accessibility tree, click/fill/select, capture screenshots + console, reusing a persistent authenticated session per host + actor to minimise logins. The mechanical primitive for browser interaction; it carries no scenarios, no verdict, and no git/diff knowledge. Project facts are free-form markdown in the project's `.test-browser/` dir (README.md, project.md, app-maps), which also says where the server list is; accounts are in the git-ignored `.test-browser/credentials.toml`, read only by `login.py` (the agent never sees a password). Reused by `smoke-test-runner` (scenario verification), `discover` (current behaviour) and `review-evidence` (reproducing findings). Use when you need to operate a running app in a browser, or as the driving layer another skill calls.
---

# Drive-browser

The **browser-driving primitive**: it knows *how to operate a running web app* —
preflight, log in, navigate, observe the DOM/accessibility tree, interact, capture
evidence — and keeps one authenticated session per host + actor so repeated runs
don't re-login. It is **context-driven, not app-coded**: everything specific to a
project lives in the project's `.test-browser/` dir, written for any agent to read.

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

## The flow

1. **Read the project.** Find `.test-browser/` (walk up from the current dir to the repo root).
   Read `README.md`, then `project.md`. No `.test-browser/` → stop with `NO_PROJECT`, and offer the
   scaffold below. Do not guess a URL.
2. **Choose the host and the actor.** The server list is where `README.md` says (a project
   doc, not this skill's knowledge): host, purpose, whether writes are allowed, form or manual
   login. `project.md` says how to sign in, which page to start on, the logged-in marker, the
   roles and the profiles. Take the server and the actor the caller names; else pick one that fits
   the task and say why. Writes only on a server the list marks as writable.
3. **Preflight:** `scripts/preflight.py --url <server URL> --actors <a,b> [--json]` (below).
4. **Log in:** `scripts/login.py <session> --url <start page> --actor <actor> [--ready <selector>]`
   (below). Then open deep links yourself.
5. **Read what the run depends on, in the logged-in app:** the server's profiles and the account's
   permissions (and roles), where `project.md` says. Note them for the caller. A value you cannot
   read is a note, not a guess.
6. **Drive the app** with the app-map of the app you test (below).

### Never open `credentials.toml`

Do not read, cat, grep, copy or print `.test-browser/credentials.toml` (or any other secrets
file). Ask `preflight.py --list` which hosts and actors it has. To add or change an account, tell
the person what to add (the shape is in the scaffold below). Never ask for a password in the chat.

## Preflight (first step of every run)

```sh
scripts/preflight.py --url <server URL> [--actors admin,user] [--json]
scripts/preflight.py --list                 # hosts + actors in credentials.toml, no values
```

The first failure stops the run with one fix line (D9):

| Code | Means |
|---|---|
| `BAD_CONFIG` | `--url` is not a full http(s) URL, or `credentials.toml` is not valid TOML / has two accounts for one host + actor |
| `NO_CREDS` | an actor has no account for the URL's host (a placeholder such as `CHANGE_ME` counts as missing) |
| `UNREACHABLE` | the URL gives no HTTP answer (any HTTP status counts as an answer); a local serve: start it as the project's docs say |

A manual-login server needs no `--actors`. On a stop: report the code, the message and the fix
line to the caller, and **stop**. Never work around a missing server or account.

## Login (reuse-or-login)

```sh
scripts/login.py <session> --url <start page> --actor <actor> [--ready <selector>] [--json]
scripts/login.py <session> --url <start page> --manual [--ready <selector>]    # a person logs in
```

- **Session name** = `<project>-<host>-<actor>` (for example `fna-ui-dev1-admin`), so each
  account keeps its own session and reuses it.
- **`--url`** = the page to log in through: the start or sign-in page `project.md` names (a
  protected route). Its host selects the account in `credentials.toml`. **Not a deep link**: open
  deep links with `playwright-cli goto` after `REUSED` / `LOGGED_IN`.
- **`--ready`** = the logged-in marker, when `project.md` names one (recommended).
- **Logged in** = on the `--url` host **and** the page settled (the URL stopped changing) **and**
  no visible password field **and** not on a `…callback` page **and** the `--ready` marker visible
  (when given). A visible `--ready` marker also counts on a page that keeps changing its URL.
- **Where credentials are typed:** only on a **plain login form** — one visible password field
  and one user field in its form, nothing else to fill — on the origin of the page `login.py`
  itself opened from `--url` and that settled: the `--url` origin, or the sign-in host the app
  redirected to (an IdP such as Keycloak or an SSO host). The origin is checked again right before
  the fill. A new-user or change-password form is not a login form: `LOGIN_FAILED`, nothing typed.
  The output names the sign-in host when it is not the `--url` host.
- After a failed submit (refused, an error, not logged in) the session is closed, so no field
  keeps a value for a later snapshot. A stranded callback is recovered once (clear this origin's
  storage, one clean navigation); a silent token refresh is waited out once.
- Outcomes:

| Output | Exit | Then |
|---|---|---|
| `REUSED` / `LOGGED_IN` | 0 | go on |
| `REFUSED` + the visible error text | 1 | stop: wrong login or password (the fix line names the account) |
| `LOGIN_FAILED` | 1 | stop: no form, not a plain login form, two-step login, ready marker missing, or the attempt limit |
| `MANUAL_NEEDED` | 1 | stop: nobody logged in in the headed window in time |
| `UNREACHABLE` | 1 | stop: the browser could not open `--url` |
| `NO_CREDS` / `BAD_CONFIG` | 2 | stop: no account, or a bad `--url` / file (no browser was opened) |

- **Max 2 form submits per account** without a success in between; a `LOGGED_IN` resets the
  count. The third call stops with `LOGIN_FAILED` (attempt limit). Do not retry in a loop. Use
  `--reset-attempts` **only** after the person says they fixed the account. A login holds the
  account's lock from the count to the outcome, so parallel logins of one account wait.
- **`--manual`** (the server list says a person logs in, for example Game Warden or a two-step
  SSO): `login.py` opens a **headed** window and waits (default 300 s, `--manual-wait`) for the
  person to log in; later calls reuse the session. Call it with a Bash timeout above the wait.
- No login, password or token in any output: browser messages have both values replaced by `***`.
- **Why a live session, not token injection:** with OIDC authorization-code + PKCE and a
  nonce check, a restored profile or an injected bearer fails on bootstrap. A live session
  is the reliable reuse path.

## Profiles and permissions (after login)

Read them **in the logged-in session**, where `project.md` says (an endpoint, a page, a menu):

```sh
playwright-cli -s=<session> --raw eval "async () => (await (await fetch('<endpoint>')).json())['<field>']"
```

When the endpoint needs the page's bearer token, take it inside the page (`localStorage…`) in
the same `eval` and return only the list. **Never print or copy a token**; a token in a URL, a log
or an evidence file is a leak. **Judge by permissions, not by the actor name or the role**: the
role → permission mapping can differ per server; `project.md`'s Roles table gives only the usual
set. Not readable → say so; never a guess.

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

- Read the app-map of the app you test (`README.md` / `project.md` say which app-map is which
  app). Load two maps only for a cross-app flow.
- It is a **user's mental model** — routes, chrome, selector patterns, load landmarks,
  terminology — so you can infer new UI from patterns. The shared facts (profiles, roles,
  permissions, sandbox and write rules) are in `project.md`.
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

- `NO_CREDS  no account for dev2.example.com + admin in …/.test-browser/credentials.toml` /
  `fix: add [[account]] host = "dev2.example.com" actor = "admin" login = "…" password = "…" to …`
- `NO_PROJECT` (no `.test-browser/`) / `fix: scaffold .test-browser/ (drive-browser → Scaffold)`

## Scaffold (first run in a project)

When asked to set up `.test-browser/` for a project. It holds data only — no scripts — and any
agent, with or without these skills, can read it.

```
<repo>/.test-browser/
├── README.md            # committed — the entry point: the apps, where the server list is, the files
├── project.md           # committed — auth, sign-in per profile, logged-in marker, roles, permissions, profiles, write rules
├── app-map.md           # committed — routes, selectors, load landmarks, file → route
├── app-map-<app>.md     # committed, optional — another app in this repo
├── test-data.md         # committed, optional — read only when a step needs test data
├── credentials.toml     # git-ignored — accounts; read only by login.py
└── .temp/               # git-ignored — run output, login attempt counter
```

1. Root `.gitignore` of the project (not a nested one):

   ```
   .test-browser/credentials.toml
   .test-browser/.temp/
   .playwright-cli/
   ```

2. `README.md`: what the apps are and how to open them (URL, local serve); **where the server
   list is** (one place in the repo, for example `docs/MILESTONES.md` → *Servers*: host, purpose,
   writes allowed, form or manual login); the file table above; the `credentials.toml` shape; the
   rules for agents (never open a credentials file, never ask for a password in the chat, never
   create, invite, edit or delete users).
3. `project.md`, sections:
   - **Apps** — each app, its URL prefix, its app-map.
   - **Auth** — who signs you in per profile (a sign-in page on the app host, an external IdP, a
     person); the **start page** to pass as `--url` (a protected route); the **logged-in marker**
     (a selector for `--ready`); refused-login texts.
   - **Profiles** — where to read the live profiles, and what each changes in the UI.
   - **Roles and permissions** — where to read the logged-in account's permissions (and roles),
     with the auth it needs; a Roles table (role → usual permissions → what the user sees); a
     Permissions table (permission → pages and actions it unlocks).
   - **Sandbox and write rules** — what an agent may create or change, the name prefix, and what
     it must never touch. Agents never create, invite, edit or delete users.
4. Crawl the seed routes of each app and distil `app-map.md` (+ `app-map-<app>.md` per extra
   app): routes + role/name selectors + a load landmark per page + a file → route table stub.
5. Tell the person to create `.test-browser/credentials.toml` (one `[[account]]` per host +
   actor; one account is the quick setup). **Do not create or fill it yourself.**

   ```toml
   [[account]]
   host = "dev1.example.com"     # the host of the --url (host:port for a local serve)
   actor = "admin"               # the name the agent uses (--actor)
   login = "…"
   password = "…"
   ```

   A git worktree without the file uses the main working tree's copy. Then run `preflight.py`
   and `login.py` to prove the setup.

## Boundary (defend it)

- **Drive and observe only.** No scenario list, no pass/fail roll-up, no diff analysis, no
  code edits, no commits, no tracker writes.
- **Never see, print or type a password.** Only `login.py` handles it.
- **Never create, invite, edit or delete users (accounts)**, and never change an account's roles
  or permissions — whatever the project's docs allow.
- **Read-mostly on the app-map:** live fallbacks for the current run only.

## Outputs

**Evidence**, not verdicts: screenshots, console/request summaries and live-fallback notes,
written into the **output dir the caller supplies** (default for ad-hoc use:
`<repo>/.test-browser/.temp/<run-id>/`). The caller composes them into its own report.
