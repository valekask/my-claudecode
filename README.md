# Claude Code Skills & Configuration

> Built on top of [obra/superpowers](https://github.com/obra/superpowers), with additions tuned to our workflow (some ideas drawn from [ryanthedev/code-foundations](https://github.com/ryanthedev/code-foundations)). **Bolded items in skill descriptions mark additions on top of the base library.**

Custom skills and configuration for Claude Code, designed around a structured development workflow that takes features from idea to implementation through collaborative planning.

## Philosophy

Each skill operates at one level of abstraction and defends its boundary:

- **Discover** - _what is_: how the app behaves today, each fact with evidence - never a decision
- **Brainstorm** - _what & why_: goals, constraints, architecture at a high level, decided from the proposal and the discovered facts
- **Plan** - _structural how_: files, callers, reuse, where new code lands
- **Execute** - _coding how_: conventions, exact code, verification

A few principles fall out of this:

- **Value compounds upstream.** Pinning down _what & why_ early makes planning and execution cheap; most collaboration happens during brainstorming.
- **Skills hand off explicitly** rather than leaking concerns - "that belongs to planning" is a feature, not a deferral.
- **The user is the integrator.** Skills don't try to be end-to-end; the human carries intent across phases and catches reuse, scope, and architecture issues at the right level.

## Development Workflow

1. **Prepare** - create the branch, task directory, and an empty proposal template
2. **Proposal** (manual) - fill in the proposal, including **verification targets** (links to the screens / Storybook stories that show the area); drop reference assets (mockups, screenshots, diagrams) into `assets/`
3. **Discover** - establish how the app behaves today in that area (full mode by default, `--fast` for simple tasks); writes the discovery file
4. **Brainstorm** - turn the proposal + discovery into an approved spec
5. **Plan** - decompose the spec into a bite-sized implementation plan
6. **Execute** - implement the plan with a fresh subagent per task in isolated context (writes the result file). **Simple tasks skip step 5** and run `executing-simple` straight from the spec instead
7. **Polish** - format, build, run the relevant reviews, and auto-apply only meaningful fixes
8. **Verify** (manual + `smoke-test-builder` → `smoke-test-runner`) - build the scenario file from the AC, review it, run it on the polished code
9. **Ship** - write the product summary + ADR (when warranted), then commit
10. **Open PR** - `open-pr` pushes the branch and opens the PR, both behind your approval (or unattended with `--agentic`)

Steps 3-7 each run in a **fresh session**. Polish mutates code _before_ verification so verification is meaningful; ship makes no code changes and never pushes - it hands off to `open-pr`, which owns the push.

### `--agentic` mode

`brainstorming`, `writing-plans`, `executing-simple`, `subagent-driven-development`, `ship`, and `open-pr` accept **`--agentic`** — for tasks driven by an orchestrator with little human attention. It raises the bar for **interrupting you**; it never lowers the bar for the work. Every review loop, exploration step, and quality gate runs exactly as normal.

| Skill | Without the flag | With `--agentic` |
| --- | --- | --- |
| `brainstorming` | clarifying questions, design walk-through, Final Review menu | digest presented as one block; **spec approval always required, at every tier**; scope cuts / non-goals made on agent judgement are tagged `unconfirmed` in the digest instead of decided silently |
| `writing-plans` | 1-3 surfaced decisions across all categories, Final Review menu | surfaces only critical surface / backend contract / genuine design fork / spec gap / scope growth / ADR conflict — decides the rest and records the reasoning in the plan; no Final Review menu |
| `executing-simple` | may ask one focused question when a single small ambiguity blocks | never asks — the same ambiguity becomes a **bail** (`needs full flow`). Every bail trigger is unchanged; autonomy buys fewer interruptions, never licence to improvise past the spec |
| `subagent-driven-development` | checkpoint after every task | no per-task checkpoint; stops only on a **structural** departure from the approved plan (unplanned file, unauthorized boundary crossing, shared-code edit, unscoped refactor, critical surface, backend contract), anything irreversible, a review failing twice, or a materially ambiguous spec |
| `ship` | asks that verification passed, asks for the commit go-ahead, offers the `open-pr` hand-off | reads `smoke-test-runner`'s result file instead of asking (**stops** on non-`pass` or a missing verdict); decides the product summary + ADR by the documented criteria; the invocation is the commit go-ahead; chains or stops instead of offering |
| `open-pr` | preview, then waits for "approved" before the push and the PR | the flag **is** the advance authorization; preview is saved as a record; adds a hard preflight (clean tree, commits ahead of base, from ≠ base, env present) and never guesses the base |

Two ideas behind it: the human's leverage is **structural** (where code lives, what it may touch), not re-reviewing logic that two review stages already checked; and the **spec is the one gate that never disappears**, because autonomous planning and execution both trust it — if it's wrong and everything below is unattended, you find out at verify with the whole change built on it. The complexity tier (`Simple` / `Medium` / `Complex`) is shown in the spec digest for **your** ratification, with one-way escalators — auth, migrations/persisted state, money math, shared code, 9+ files — that can raise it but never lower it.

**After ship**, `prepare uat <task>-<slug>` opens a follow-up round (its own branch + a `<task>-<slug>-uat.md` ledger) for UAT feedback, bugfixes, and change requests on shipped work; the items run back through Execute → Polish → Verify → Ship. **Off to the side**, a `<task>-<slug>-discussion.md` captures a ticket conversation and a proposed answer (no branch) for tickets that need thought, not code — written on request from the template `prepare` keeps, not via a `prepare` mode.

## Skills

### Workflow skills

#### `prepare`

Scaffolds what you're about to work on, in one of two modes. The mode is **stated, never inferred**: `uat` as the first argument, otherwise a new task.

- **new task** (`prepare <task>-<slug>`, default) - creates the working branch (off the repo's default branch, or a release branch via `--base`), the task directory, and a light `<task>-<slug>-proposal.md` (ticket / title / description / technical notes / **verification targets**) for the user to fill in. Hands off to `discover`, then `brainstorming`.
- **uat** (`prepare uat <task>-<slug>`) - opens a post-ship follow-up round on an existing task: a `<task>-<slug>-uat` branch off the integration base (the original branch is usually merged) and a `<task>-<slug>-uat.md` ledger for UAT feedback, bugfixes, and change requests. Hands off to execution (`executing-simple` for a small round, `writing-plans` → `subagent-driven-development` when the round needs a plan).
- **Decides, never prompts** - acts where the state is unambiguous (folder + branch already there → report and write nothing; folder without a branch → create it and reuse the files, never overwriting a proposal) and **refuses** where it isn't (a shipped task, or `uat` with no result file). A refusal is terminal: a human can read it, an orchestrator can handle it, where a prompt would just hang an unattended run. The only thing it asks for is a missing task name.
- **Branch/files only** - creates and switches; never fetches, pulls, or commits, so the base is whatever your local default branch is. Name check is advisory; the grammar (`<task>-<slug>[-<branch-type>]`) lives in `docs/CONTRIBUTING.md`.

#### `discover`

**Establishes how the app behaves today** in the area a proposal touches, so the spec is decided from facts rather than assumptions about existing behaviour. Writes `<task>-<slug>-discovery.md`. **Facts only** - no approaches, scope calls or AC; those are `brainstorming`'s. **Drives the browser via `drive-browser`** (through the behaviour-checker subagent); owns only _what to check_ and _what the facts are_.

- **Runs on `opus` at `medium` effort** - its facts feed the spec, and a missed or wrong fact costs most later; the browser observation inside it runs on `sonnet` at `medium` (behaviour checker)
- **Two modes** - **full** (default): observe in the running app and Storybook, then confirm against code, unit tests, ADRs, git lineage, past task artifacts and related repos (e.g. the backend). **`--fast`**: app + Storybook only, for simple tasks
- **Targets** - the proposal's verification targets first, then ticket links, `.test-browser/` defaults and app-map navigation. A target that doesn't show the thing (a dashboard without the widget in question) is recorded as a mismatch, and a precise **Targets needed** entry asks for a better one - it never blocks or asks mid-run
- **Every fact has evidence and a strength level** - `confirmed` (two sources agree), `single source` (the evidence line says which), or `conflict` (sources disagree - listed first, never decided silently downstream). No evidence → *Not checked*
- **Read-only everywhere** - no code edits, no app/dashboard configuration changes, no git writes or branch switches, in any repo
- **Browser observation runs in a behaviour-checker subagent** (`behaviour-checker-prompt.md`, dispatched on `sonnet` at `medium` effort - observation is mechanical, and every claim needs evidence). It confirms each target actually shows the thing before trusting it, never saves settings or edits a dashboard, and reports symptoms only - no screenshot means `not checked`. `brainstorming` reuses the same template for a single behaviour nobody checked

Why it exists: in a review of past UAT rounds, most spec misses were knowable at spec time - an untested premise about existing behaviour, a screen that reads the changed value, a nearby UI pattern - and the verification links the user already supplied were only used at smoke-test time.

#### `brainstorming`

Turns a proposal into an approved spec - a contract specifying **what + why** (goals, constraints, architecture, acceptance criteria). **Decides from the discovery file** when one exists: confirmed facts are settled, conflicts become questions, and its open questions join the question list.

**Understanding the proposal:**

- Read the proposal file, any reference assets (mockups, screenshots, diagrams), **and the discovery file**
- **Clarify intent** - confirm the problem statement; ask one focused question only if the proposal is unclear
- **Targeted codebase exploration** - understand how the area being touched currently works (not generic pattern hunting). **After a full discovery, only its gaps; otherwise also a "who else reads this?" sweep** of the screens, modes and features that consume what changes. **A decision that rests on existing behaviour cites the code or fact that proves it**; behaviour nobody checked goes to a behaviour-checker subagent (`discover`'s template) rather than a guess
- **Classify task complexity (Simple / Medium / Complex)** - sets ceremony level
- Assess scope - flag and decompose if multiple subsystems
- Ask clarifying questions one at a time to fill any remaining gaps - **the discovery's open questions and conflicts included, in order of impact**

**Never silent on scope:** a scope cut, non-goal or "locked" choice made on the agent's own judgement is asked, or (with `--agentic`) tagged `unconfirmed` in the *Decisions* section so the digest shows it as an open question. These are the calls UAT overturned most often.

**Exploring approaches:**

- Research best practices when relevant (Medium / Complex)
- Propose 2-3 approaches with trade-offs; lead with the recommended one
- **Each approach states its scope and hardest part**
- **Edge states at every tier** - how the new behaviour handles empty / error / loading / boundary / filters / timezones, starting from the discovery's *Edge states today*
- **Convention wins** - codebase consistency over "best practice" unless there's a concrete defect

**Presenting the design:**

- Present in sections, get approval after each
- Cover architecture, data flow, error handling, testing approach
- **Acceptance criteria** - numbered `AC-1`, `AC-2`, … each **observable and falsifiable**, stating what must be true, never _how_ it gets verified. Choosing the mechanism is a downstream decision: `writing-plans` maps the unit-testable ones to test steps, `smoke-test-builder` turns the UI-observable ones into browser scenarios, and **both must account for every AC** - covered or explicitly declined with a reason, so one that falls between them surfaces at manual verify instead of vanishing

**Final review (before handoff):**

- **Size-aware digest** - skim-able sectioned summary grouped by natural seams (1-5 sections depending on spec size)
- Five-option menu: walk by section / show full digest / approve / save / discuss
- Approve hands off to `writing-plans` (fresh session recommended for clean context)
- **Reviewer on another model** - the spec-document-reviewer runs on `sonnet` at `high` effort: a different model from the author doesn't share its blind spots
- **Consults `advisor` at key moments** - failure/state-lifecycle decisions, its own hedges, user-visible `unconfirmed` calls, partly covered risks; plus one pre-mortem before the review loop (Medium/Complex)

#### `writing-plans`

Translates a spec into an implementation plan - the **how** for the spec's _what + why_. Bite-sized steps with exact file paths, complete code, and verification commands. Best invoked in a **fresh session** so the spec + proposal + assets are the only inputs.

**Understanding the spec:**

- Read the spec + proposal first
- Split into separate plans if the spec covers multiple independent subsystems

**Designing the file structure:**

- Map which files to create or modify; each file has one clear responsibility
- **Trace callers** - when changing a function's signature or behavior, grep for every caller (direct and indirect) and add them to the file list
- **Blast radius check** - link every changed file to a requirement from the ticket or proposal, count outside callers, and look for a smaller way when a change is not needed or too big for what it gives. May drop an AC the spec added on its own (marked in the spec), never what the ticket asks. On a release or hotfix base the smallest solution that meets the main goal wins

**Surfacing decisions (before writing tasks):**

- **Reuse check** - before planning new code, grep for existing similar functionality; ask before creating new
- **Spec gaps** - surface structural ambiguities the plan would otherwise resolve by guessing
- **Scope concerns** - flag phases that look bigger than the spec implies; ask split/defer/keep
- 1-3 highest-leverage items max via AskUserQuestion; skip if nothing material is flagged

**Writing the tasks:**

- Each step is bite-sized (2-5 min) with exact file paths, complete code, and verification commands
- **Comprehensive test coverage** - every scenario in the spec's Testing Approach maps to a concrete plan step
- **AC traceability** - reads the spec's acceptance criteria and splits them: unit-testable AC get a plan step citing `covers AC-n`; the rest are listed as declined with a reason (never dropped silently). Every AC lands in exactly one list

**Final review (before execution):**

- Same size-aware digest pattern as brainstorm - sectioned summary grouped by natural seams
- Five-option menu: walk by section / show full digest / approve / save / discuss
- **Approve routes** to `subagent-driven-development` - once a plan exists, that's the executor (no second menu). The inline lane is `executing-simple`, which skips planning entirely and works from the spec
- **Reviewer on another model** - the plan-document-reviewer runs on `sonnet` at `high` effort
- **Consults `advisor` at key moments** - same triggers as `brainstorming`, plus a new user-facing AC born at plan time; one pre-mortem before the review loop (Medium/Complex)

#### `advisor`

An **independent, deeper read on one hard decision** before the author commits to it. Dispatches the **`advisor` agent** (`agents/advisor.md`: **`opus` at `max` effort**, read-only tools) with a short brief - the decision, options, leaning, the doubt, evidence *paths* and constraints, **never the author's reasoning** - so it reads the code and artifacts itself rather than agreeing with a framing.

- **Triggers** (from a review of recent tasks where spec/plan decisions caused rework) - failure / invalid-input / state-lifecycle decisions (above all a fallback that fails open), the author's own hedge ("known risk… if", "accepted", "no precedent"), `unconfirmed` calls on user-visible behaviour, a named risk only partly covered, a shared-library edit for one consumer; plus one pre-mortem before the gate. **Not** the approach choice when precedent settles it - that never failed
- **Returns** premise check, recommendation, confidence, as many cited reasons as needed, main risk, what was missed, needs-human. Max 3 consults per phase
- **No artifact** - the answer goes back to the caller; its trace is "settled by: advisor" in the Decisions section, or `unconfirmed` + the objection when the author overrules it
- **Panel of other providers** - before the Opus advisor answers, the same brief goes to models of other providers through `second-opinion` (Codex for a consult while writing; Codex + Fable for the pre-mortem and direct calls). The Opus advisor forms its own view first, then judges the panel and adds a **Panel** line (who agrees, who differs). A split panel reaches the human gate as an `unconfirmed` objection. No panel available → a plain Opus advisor, as before
- Called by `brainstorming` and `writing-plans`; also directly as `/advisor <decision>`
- **Split** - the skill holds the caller's side (triggers, brief, what to do with the answer); the agent holds the advisor's side (how to work, answer shape, model, effort, tools)

#### `second-opinion`

**A read from a model of another provider or tier** (Codex, Fable, …), with the calling Claude session owning the result. One runner (`scripts/so.py`) knows each CLI, its models, effort and budget; roles (`reviewer`, and `advisor` / `advisor-deep` as a parallel **panel**) are just a prompt template + a JSON schema.

- **Budget-aware** - `check` never makes a paid call: Codex is refused when its saved 5-hour / weekly quota is over the cap; a `claude -p` provider (Fable) has a daily USD cap from the runner's own spend log, and each call gets `--max-budget-usd` = what is left
- **Fallback** - model → next model (unsupported), provider → next provider (quota / budget / repeated error), nothing left → `unavailable` with every reason
- **Claude owns every finding** - each claim is checked in the code (confirmed / duplicate / rejected); what Claude cannot confirm is disputed once, in the same model session; its source tag and the ledger counts stay in `review.md`, so you can later see how much each model found
- **Config, not code** - `defaults.json`, then `~/.claude/second-opinion.json`, then `<repo>/.claude/second-opinion.json`
- Called by `polish` (role `reviewer`) and `advisor` (panel roles); directly as `/second-opinion check`

#### `subagent-driven-development`

The **default executor**. Implements the plan task-by-task. Each task is implemented by a fresh subagent in isolated context, then reviewed in two stages, with a user checkpoint before the next task.

**Setup:**

- Read plan + spec, extract all tasks, create task tracking

**Task loop (per task):**

- Dispatch an implementer subagent with the task's full text and the context it needs (never your session history)
- **Spec compliance review** subagent runs first - implementer fixes any issues, re-review until clean
- **Code quality review** subagent runs second - same loop
- **User checkpoint** - report files changed, review status, and any concerns; wait for "continue" before the next task
- Bridge dependencies between tasks - summarize what prior subagents built

**Wrapping up:**

- Write a result summary with files changed, review history, and test results

#### `executing-simple`

The **inline alternative for simple tasks** - works directly from the **spec**, with no plan phase, no subagents, and no review stages. For work where decomposing it into a plan would cost more than doing it.

**Which executor is unambiguous - it's the artifact, not a judgment call:** a plan exists → `subagent-driven-development`; a spec but no plan → `executing-simple`.

- **Input is the spec** (`<task>-<slug>-spec.md`, typically from `brainstorming --agentic`), which must already carry numbered **AC** and a ratified **tier**. This skill reads both and writes neither - `brainstorming` owns that artifact
- Locate the code, make the change, add unit tests where the project expects them, run the tests covering what you touched, write `<task>-<slug>-result.md`, and emit `Result saved to <abs path>` verbatim so an orchestrator can detect completion
- **Bails** (`needs full flow`, changing nothing further) when reality departs from the spec - unplanned file or location, unauthorized boundary crossing, shared-code edit (on a release or hotfix base even when the spec names it), unscoped refactor, a one-way escalator surfacing mid-flight (auth, migration/persisted state, money math), or an ambiguity where two readings produce materially different code. **A bail is a success condition**, not a failure; improvising past one is the failure
- **AC aren't traced in this lane** - mapping each AC to a test is the plan phase's job, so here they're browser-proven or waived. Unit tests are still written; the result file says which is which, because downstream `ship` gates read that ledger
- Owns nothing else: no branch/worktree, no gates or formatting (`polish`), no browser verification (`smoke-test-runner`), no commit/push/PR (`ship` / `open-pr`)

#### `writing-adr`

Captures an **Architecture Decision Record** - a committed snapshot under `docs/adr/` of _why_ complex code is the way it is, plus the edge cases and non-obvious constraints that aren't recoverable from the code. Code is the primary source for _what_; ADRs are the durable secondary source for _why_.

**Gating:**

- **Never auto-written** - opt-in judgment call. Record only when the change is costly to reverse, the reasoning isn't obvious from code, and genuine alternatives existed
- Invoked from `ship` (after verification) when a change warrants one. Execution records the inputs (decisions / concerns / non-obvious constraints) in the result file; `ship` decides whether to capture the ADR

**Two types:**

- **Feature-level** (`<task>-<slug>.md`) - immutable session snapshot (summary / why / key decisions) with a **mandatory edge-cases section**; change by superseding; the default
- **System-wide** (`NNNN-<component>.md`) - living, system-shaping decisions, edited in place to stay current; on explicit request

**Sources:**

- Spec, plan, and result file from the workflow artifacts; the **actual code** for edge cases (read the guards); **git history** when writing retroactively
- Lifecycle: feature-level ADRs are immutable (supersede to change); system-wide ADRs are living (edit in place, log each decision change in a linked feature-level ADR). Writes the file but does not commit (the user commits)

#### `writing-result-product`

Writes the **product-facing summary** (`<task>-<slug>-result-product.md`) - a plain-language companion to the result file for managers / PMs / stakeholders, with no file paths or code. Reads the spec (what + why) and the result file (what shipped, edge cases).

- **Opt-in** - written for user-facing changes at `Medium` / `Complex` tier; **skipped for `Simple`-tier changes** (a one-screen tweak needs no stakeholder document) and for pure internal refactors at any tier. Always available on request
- Invoked from `ship`; moved out of `subagent-driven-development` to keep execution lighter
- Runs on `sonnet` in a **forked subagent** (`context: fork`) - a skill's `model:` lasts for the rest of the caller's turn, so the fork keeps `ship`'s ADR and commit on the session model. `ship` passes the task name as the argument

### Quality gates

#### `checklist-review`

Checklist-driven review of changes before PR. **207 checks across 14 parallel agents** (naming, clean code, defensive programming, architecture, data flow, state management, regressions, security, test quality, styling, forms, performance, migration safety, standards drift). End-to-end data-flow tracing now lives in the separate `trace-dataflow` skill.

**Scoping:**

- Pick the diff to review (staged / unstaged / branch / path)
- Activate agents based on changed file types

**Checking:**

- Agents flag broadly in parallel - false positives are fine. **Pattern checks** (naming, clean code, test quality, styling, standards drift) run on `sonnet`, **judgment checks** (defensive, architecture, data flow, state, safety, forms, performance, migration) on the session model - both at `medium`, never lower, since a missed flag can't be recovered later
- **Investigation phase** verifies each flag with full file context, classifies severity, and dismisses false positives - at `high` effort, because it decides what's real

**Reporting:**

- Single merged report grouped by severity (Critical / High / Medium / Low)
- Verdict: Yes / No / With fixes
- **Persistence is opt-in** - saves to `<task>-<slug>-checklist-review.md` with `--save`, on user request, or automatically on every later review once a report exists. Tracks Open / Fixed / Skipped / Wontfix across iterations

Reports findings - does not auto-fix.

#### `trace-workflow` & `trace-dataflow`

Two focused, report-only correctness reviews that complement `checklist-review` (and each other). Both are narrower and faster than the full checklist run — reach for them when logic or cross-layer wiring is the risk.

- **`trace-workflow` — branch-level.** Verifies decision-point correctness _within and across functions_: asymmetric sibling branches, missing cases (no `else` / no `default` / unhandled enum), nullish gaps, dead branches, and cross-function mismatches. **Use when** a change adds or modifies conditional logic. Reports Critical/High only.
- **`trace-dataflow` — flow-level.** Traces data, interaction, and error flows _end-to-end across layers_ (service → effect/updater → state → selector → container → template): data-shape mismatches between steps, unhandled error/loading states, race conditions, missing cleanup, inconsistent error handling across paths. **Use when** a change crosses layers — service/store + component, effects/reducers/selectors, or HTTP calls.

Rule of thumb: _logic changed_ → `trace-workflow`; _wiring crossed layers_ → `trace-dataflow`; both can apply to the same change.

#### `formatting`

Applies Prettier and code organization to locally modified files.

**Organizing TypeScript:**

- Group and sort imports (Angular core → modules → NgRx → external → internal → relative)
- Reorder class members per Angular's lifecycle convention
- Add curly braces to single-line blocks; enforce consistent-return

**Formatting:**

- Run Prettier on all changed `.ts`, `.html`, `.scss` files

Runs on `haiku` in a **forked subagent** (`context: fork`) - without the fork, its `model:` would hold for the rest of the caller's turn and `polish` would continue on Haiku.

#### `polish`

The **pre-verification quality pass** - the one phase that mutates code after execution. Runs after execution and _before_ manual verification, so verification happens on clean, gated code.

- **Format** first (runs `formatting`), then **select gates by risk**: a **pluggable primary reviewer** (CodeRabbit or built-in `/code-review`) always, plus `/security-review`, `trace-workflow`, `trace-dataflow`, `checklist-review`, or `/simplify` (surface-only) when the change warrants them
- **Each gate dispatched with an explicit model + effort** matched to the thinking it does - `trace-*` at `xhigh`, `/security-review` at `high`, `checklist-review` and `/simplify` at `medium`, the CodeRabbit wrapper on `sonnet` - rather than inheriting whatever the session runs at
- **Effort-tuned primary review** - when the built-in reviewer runs, its effort level (`low` → `max`) is **judged from the diff**, not from file count alone: mechanical diffs get `low`, cross-layer or security-sensitive work `high`, migrations / auth / money math `xhigh`-`max`. A higher level only costs time and tokens — it never widens what polish auto-applies — so unsure means go up a level. The level and its reason land in the ledger
- **Second opinion** - a model of another provider (Codex first, Fable as a capped fallback, via `second-opinion`) reviews the same change in parallel whenever its quota allows, at an effort one step lighter than the change's risk tier; this session checks each of its findings in the code, disputes what it cannot confirm, and only then lets it into the list. Unavailable → skipped with the reason, never a failure
- **Compare mode** (`--compare`) runs both reviewers and reports each one's unique catches — for evaluating which to standardize on; pins the built-in to `medium` so the comparison is apples-to-apples
- **Auto-applies only meaningful fixes** - High-confidence + Critical/High + mechanical. Everything else (Medium/Low, uncertain, judgment-dependent) is surfaced, not changed. Bounded to 3 fix→recheck loops per gate
- Saves the **full report** (all severities) to `<task>-<slug>-review.md` for rule-tuning; makes no commits

### Verification

Browser verification is **layered**: `drive-browser` owns the mechanics (preflight, login, driving), `smoke-test-builder` owns _what to test_ (the scenario file), and `smoke-test-runner` owns _running it_ and _what the result means_ (the result file). The split keeps driving knowledge in one place and lets a person review the scenarios before a browser opens.

Project facts live in the project, never in a skill, and any agent can read them:

- **`<repo>/.test-browser/`** (committed, free-form markdown) - `README.md` (the entry point: the apps, where the server list is), `project.md` (auth and sign-in per profile, the logged-in marker, roles, permissions, profiles, write rules), `app-map*.md`, `test-data.md`. Scripts never parse them; the agent reads them and decides
- **The server list** - one place in the repo that `README.md` points to (for example `docs/MILESTONES.md`): host, purpose, writes allowed, form or manual login
- **`.test-browser/credentials.toml`** (git-ignored) - `[[account]]` host + actor + login + password, read **only** by `login.py`; a git worktree uses the main working tree's copy

#### `drive-browser`

The **browser-driving primitive** - operates a running web app and observes it: navigate, read the accessibility tree, click/fill/select, capture screenshots + console. **Carries no scenarios, no verdict, and no git/diff knowledge** - those belong to its callers.

- **Driver is the Playwright CLI** (`playwright-cli`) via Bash, no MCP - so it works from any subagent context; `snapshot` returns the accessibility tree as refs to pass to `click`/`fill`
- **Context-driven, not app-coded** - the agent reads `.test-browser/README.md` and `project.md`, picks a host and an actor, then runs the scripts; it reads profiles and permissions itself in the logged-in app
- **Preflight** (`preflight.py --url --actors`) - stops early with a reason code and **one fix line**: bad URL, no account for the host + actor, unreachable; `--list` names the hosts and actors that have an account, never a value
- **Login without seeing a password** (`login.py <session> --url --actor [--ready]`) - one persistent session per host + actor; "logged in" = the `--url` host + a settled page + no password field + not on a callback + the `--ready` marker; types only on a plain login form, on the `--url` origin or the sign-in host the app redirected to; `REFUSED` with the visible error; max 2 failed submits per account; `--manual` opens a headed window for a person. `playwright-cli fill` echoes values and snapshots show them, so the password goes through a short-lived 0600 `run-code` file instead
- **Reaper** (`kill-playwright-browsers.sh`) - kills only the named Playwright sessions, never a real Chrome
- **Theme-proof selectors** - ARIA role + accessible name first, then `data-testid`, then semantic classes, structural CSS last

#### `smoke-test-builder`

Turns acceptance criteria (a spec, a ticket, an AC list) - or, as a fallback, a diff - into a **scenario file** (`<task>-<slug>-smoke-scenarios.json`, format 1). **No browser.**

- **Every AC is accounted for** - covered by a scenario (`covers`) or declined with a reason; an observable AC with no UI yet still gets a scenario, so it fails
- **Target and actor per scenario** - picks the host from the project's server list and the actor from the accounts (`preflight.py --list`) and `project.md`'s roles; cross-app effects get a scenario under the same AC
- **Safe operations by default** - no delete / disable / soft-delete steps (only "the control is visible and clickable"); edits only on objects the scenario creates; writes only on a server the project's server list marks as writable; never creates, invites, edits or deletes users (an AC that needs it is declined)
- **Validated** - `validate-scenarios.py` (stdlib) rejects unknown keys and bad shapes; an all-declined file (no scenarios) is valid but never run
- **Runs on `sonnet` at `high` effort** - mapping AC to observable checks and choosing actor, server and data within the write rules is judgment: a wrong scenario is false coverage nobody sees until UAT; Opus is not needed for it

#### `smoke-test-runner`

Runs a scenario file in a real browser and writes the **result file** (`<task>-<slug>-smoke-result.json`, format 1). **Drives the browser via `drive-browser`.** **Verify-and-report only** - never edits the scenario file, fixes code or ships.

- **Safety rule on shared servers** - change only what this run created; never create, invite, edit or delete users; ask before any delete or disable; log every created object in `created`
- **Result for an agent first** - `verdict` / `summary`, and a `failure` object (step, selector, url, max 5 console errors, failed requests without queries or headers) on every failed or blocked scenario, at every evidence level
- **Evidence levels** - `--evidence none|fail|full` (default `fail`): `fail` keeps one screenshot + console dump per failed / blocked scenario; `full` keeps one screenshot per scenario (region + caption, no annotation in the image) plus up to 5 **Also noticed** paper cuts
- **Mechanical roll-up** - `result.py init / finalize / validate` derives counts, verdict and summary and checks the file against the scenario file (same scenarios, same fields, same file), a login for every actor that ran and the expected profiles the agent observed per target; `finalize` removes query strings and secret-like values from failure details and validates before it writes, so an invalid result lands as `blocked`, never as a stale `pass`
- **HTML on demand** - `render-report.py` renders the report later, without a re-run
- **Runs on `sonnet` at `medium` effort (trial)** - browser driving is the token-heavy part; a false `pass` is the risk to watch, since the ship gate trusts the verdict — go back to `high` if a verdict is ever wrong

### Finishing

#### `ship`

The **finalize phase**, run _after_ manual verification + smoke test pass. Documents the verified change and commits it - **no code changes, never pushes itself**.

- Invokes `writing-result-product` (user-facing changes at `Medium` / `Complex` tier - `Simple` skips it) and `writing-adr` (when warranted)
- Shows `git status` / `git diff`, proposes a commit message in the repo's style, then commits on your go-ahead (with `--agentic`, the invocation is that go-ahead - the commit is local and revertible, which is what makes it the one git write a flag may authorize)
- **Hands off to `open-pr`** - after committing it asks whether to open a PR for the branch (offered only on a non-default branch with an `origin` remote); declining leaves the branch local and unpushed. With `--agentic` it chains or stops instead of asking
- **Verification is read, not assumed** - with `--agentic` it takes `smoke-test-runner`'s result file from the task dir and **stops** on non-`pass`, a result that `result.py validate` rejects, or a missing verdict, rather than trusting an unattended pipeline
- **Never** adds a `Co-Authored-By:` footer, amends, rebases, or pushes - pushing belongs to `open-pr`, behind its own approval

#### `open-pr`

Opens a pull request from the current branch. Drafts the PR, shows a **preview** (`from → base`, title, description), and waits for your **approval** before anything touches the remote - then pushes the branch and creates the PR via the **Bitbucket Cloud REST API** (`gh` has no Bitbucket equivalent).

- **Runs on `sonnet`** - drafting a PR from the commits is mechanical; the model override ends with the turn, so your approval reply runs on the session model
- **Preview-then-approve** - nothing is pushed or opened until you reply "approved" / "proceed"; that approval is the explicit, in-the-moment push authorization
- **`--agentic`** - the flag supplies that authorization in advance, so the preview becomes a saved record instead of a gate. In exchange it adds a hard preflight (clean working tree, at least one commit ahead of the base, from-branch ≠ base, env vars present), refuses to guess a non-default base, and never retries a failed create. `BITBUCKET_REVIEWERS` is expected to hold **automation** accounts in this mode - a bot reviewer costs no human attention on an auto-opened PR. The same-name push guard is not relaxed by any flag
- **Safe-push guard** - only ever pushes the current branch to a **same-name** remote branch (`git push -u origin HEAD`) and verifies the upstream afterwards; never pushes to, or tracks, the base branch (guards against the past "branch tracked the base, push landed on it" mistake)
- **Derives** workspace + repo slug from `origin`; base branch defaults to the repo default (override with `--base`); title/body drafted from the branch's commits and any task artifacts
- **Auth via env** - reads `BITBUCKET_EMAIL` + `BITBUCKET_API_TOKEN` (Basic auth uses the email, not the username); the token must belong to the identity with repo access. Never edits code, commits, amends, or force-pushes

## Artifacts

All artifacts live in `.claude/temp/<task>-<slug>/` and are named `<task>-<slug>-<file-type>.md`, where:

- **`<task>`** is the Jira ticket number (e.g. `FNA-1234`),
- **`<slug>`** is `<scope>-<subject>` — 2–3 lowercase dash-separated words (e.g. `timeline-hover`); the scope vocabulary is project-defined,

so a full path looks like `.claude/temp/FNA-1234-timeline-hover/FNA-1234-timeline-hover-spec.md`. Branches follow the same stem: `<task>-<slug>` (follow-up rounds add a branch-type: `<task>-<slug>-uat`). **`docs/CONTRIBUTING.md`** is the authoritative source for the branch, commit, and PR conventions; the artifact/directory naming above is the workflow's own.

| Artifact            | File                                                                             | Created By                            | Description                                                                                                                                                                                                              |
| ------------------- | -------------------------------------------------------------------------------- | ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **Proposal**        | `<task>-<slug>-proposal.md`                                                             | `prepare` (template) + User (content) | Initial feature request, requirements, context. `prepare` scaffolds the template; the user fills it in                                                                                                                   |
| **Assets**          | `assets/`                                                                        | User                                  | Mockups, screenshots, diagrams, reference material (user creates the dir when needed)                                                                                                                                    |
| **Discovery**       | `<task>-<slug>-discovery.md` + `assets/discovery/`                                       | `discover`                            | How the app behaves today in the area the proposal touches: facts `F-1`, `F-2`, … each with evidence and a strength level (`confirmed` / `single source` / `conflict`), affected surfaces, nearby patterns, edge states today, proposal-vs-reality, targets used/needed, open intent questions. Read by `brainstorming`; its targets are reused by `smoke-test-builder` |
| **Spec**            | `<task>-<slug>-spec.md`                                                                 | `brainstorming`                       | Approved specification: goals, constraints, architecture, scope (what + why, not how). Carries the numbered **Acceptance Criteria** (`AC-1`, `AC-2`, …) that `writing-plans` and `smoke-test-builder` read                        |
| **Plan**            | `<task>-<slug>-plan.md`                                                                 | `writing-plans`                       | Implementation plan: file structure, bite-sized tasks, code snippets, test commands. Cites the AC each test step proves, and lists the AC it declines with reasons                                                        |
| **Result**          | `<task>-<slug>-result.md`                                                               | `subagent-driven-development` / `executing-simple` | Summary of implementation: files changed, decisions made, test results                                                                                                                                                   |
| **Smoke scenarios** | `<task>-<slug>-smoke-scenarios.json`                                                     | `smoke-test-builder`                  | Browser scenarios (format 1) derived from the spec's AC: target, actor, route, steps, expected per scenario, each citing the AC it `covers`; declined AC listed with reasons. Checked by `validate-scenarios.py`; reviewed by a person before the run |
| **Smoke result**    | `<task>-<slug>-smoke-result.json` + `assets/smoke/` (+ `<task>-<slug>-smoke-report.html` on request) | `smoke-test-runner`                   | Machine-readable result (format 1): verdict, counts, per-scenario status + actual, a `failure` object for every fail / blocked, evidence at the chosen level, created objects. The HTML report is rendered on demand by `render-report.py` |
| **Review**          | `<task>-<slug>-review.md` (`polish`), `<task>-<slug>-checklist-review.md` (`checklist-review`) | `polish` / `checklist-review`         | `polish` saves the consolidated findings (all severities) to `<task>-<slug>-review.md` for rule-tuning. `checklist-review` run standalone tracks item status (Open / Fixed / Skipped / Wontfix) in `<task>-<slug>-checklist-review.md` |
| **Product Summary** | `<task>-<slug>-result-product.md`                                                       | `writing-result-product`              | Product-facing summary for managers / stakeholders - what shipped and how it behaves, in plain language (no file paths or code). Opt-in - written for user-facing changes at `Medium` / `Complex` tier, skipped for `Simple` tier and internal refactors, always available on request (invoked from `ship`)  |
| **UAT / Follow-ups** | `<task>-<slug>-uat.md`                                                                 | `prepare uat` (template) + User        | Post-ship work ledger: UAT feedback, bugfixes, and change requests on shipped code. Each item tagged `uat` / `bug` / `change` with a status (`open` → `in-progress` → `done` · `wontfix`) and the fixing commit                |
| **Discussion**      | `<task>-<slug>-discussion.md`                                                            | On request (`prepare` holds the template) + User | Optional conversation + proposed answer for a ticket that needs thought, not (yet) code. 1–2 topics per file; no branch                                                                                        |

> **ADRs are the exception.** Unlike the temp artifacts above, an Architecture Decision Record (`writing-adr`) is **committed** and lives in `docs/adr/`, not `.claude/temp/`. It's a durable record of _why_, not a per-task working file.
