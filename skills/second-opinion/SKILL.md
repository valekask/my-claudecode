---
name: second-opinion
description: "Get an independent read from a model of another provider or tier (Codex, Fable, ...) through one runner that knows each CLI, its model list, effort and budget — and handle what comes back: the calling Claude session checks every claim against the code, disputes the ones it cannot confirm in the same model session, and owns the result. Role `reviewer` is a gate of `polish`; roles `advisor` / `advisor-deep` are the panel of the `advisor` skill. Checks availability and quota before any paid call and skips cleanly when there is none. Read-only on the reviewed repo. Use when a skill names a second-opinion role, or directly as /second-opinion check."
---

# Second opinion

A model with different training has different blind spots. This skill runs one, for a **role**, and
gives its answer back to the calling session — never straight to the user. **The calling Claude
session owns every result.** A second-opinion finding becomes a finding of the review only after
Claude confirms it in the code, or after a short dispute with the model that raised it.

## The runner

`scripts/so.py` (stdlib Python) is the only thing that knows how to call a model. Roles know
nothing about CLIs; adapters know nothing about roles. Run it from any directory; every command
prints one JSON object.

| Command | What it does |
|---|---|
| `so.py check <role>` | Is a provider of the role usable now? `ok` + provider/model/effort, or `unavailable` + why. **Never makes a paid call.** |
| `so.py run <role> --cwd <repo> --out <file> --task <task> --var K=V …` | Fill `roles/<role>.md`, call the first usable provider, write the result (`output` = JSON in the role's schema) |
| `so.py reply <run-file> --out <file> --var DISPUTES=@<file>` | Continue **the same model session** with `roles/<role>-reply.md` |

A `--var` value that starts with `@` is read from that file. `--effort low|medium|high|xhigh|max`
overrides the role's default.

**Fallback order.** The role lists providers; each provider lists models. A model the CLI rejects as
not supported → the next model (and it is skipped until the CLI version changes). A quota or budget
error → the next provider. A timeout (`timeout_s`) → the next provider at once: a retry would double
the wait, and on a capped provider book a second allowance. Any other error → one retry, then the next
provider. Nothing left →
`status: unavailable` with every reason; the caller skips the role.

**Budget, per adapter:**

- `codex` (subscription): after each run the runner saves Codex's own quota numbers (5-hour and weekly
  `used_percent`) from the session file (`$CODEX_HOME`, default `~/.codex`). `check` refuses when a window is over `max_used_percent` and has not reset.
- `claude` (e.g. Fable, `claude -p`): a **daily USD cap** (`daily_budget_usd`) from the runner's own
  spend log. Each call first **reserves** its allowance under a lock — what is left today, at most
  `max_call_usd`, rounded down — and passes it as `--max-budget-usd`; the real cost replaces the
  reservation, and a call whose cost is unknown (timeout, crash) keeps it. A damaged spend log counts
  as the whole day spent. Cost is the CLI's list-price
  figure — with a claude.ai login it measures use of the plan, not money billed.

**Config:** `defaults.json` here, then `~/.claude/second-opinion.json`, then
`<repo>/.claude/second-opinion.json`, merged key by key (a list replaces the list below it).
`defaults.json` is generic: it shows the structure and works with no setup — Codex on its own default
model, a small-budget `claude` provider that no role uses. Your models, extra providers (e.g. Fable),
caps and role order go in `~/.claude/second-opinion.json`. An empty `models` list means the CLI's own
default model. State (quota cache, spend): `~/.local/state/second-opinion/`.

Sandbox: Codex runs `--sandbox read-only`; Claude runs with Read/Grep/Glob and read-only git only,
`dontAsk`. Neither can write to the repo.

## Role: reviewer

Called by `polish` as a gate. Every step below is the **calling session's** job.

### 1. Check — at gate selection

`so.py check reviewer --cwd <repo>`. `unavailable` → the gate is skipped; the ledger line is the
reason as returned (`skipped: codex weekly quota 91% used, resets …; fable daily budget used`). It
never fails polish.

### 2. Run — in parallel with the other gates

Start it with Bash `run_in_background` (not a subagent: the main session handles the answer), at the
same time as the other gates:

```sh
python3 <skill>/scripts/so.py run reviewer --cwd <repo> --task <task>-<slug> \
  --out <task dir>/<task>-<slug>-second-opinion.json \
  --var 'SCOPE=uncommitted changes against HEAD: run `git status --porcelain` and `git diff HEAD`; read untracked files whole' \
  --var 'REQUIREMENTS=<spec path> (acceptance criteria AC-1..AC-n); <plan path if any>'
```

Give it **no** findings of other gates — its independence is the point. Effort: the caller picks it
from the change's risk (polish: its risk tier, see the polish skill); with no `--effort`, the role
default (`medium`) applies.

### 3. Check every finding against the code

When the run ends, read `output.findings`. For each one, read the code it names and give it one
outcome:

- **duplicate** — another gate already found the same problem at the same place. Merge them; the
  merged finding gets `confidence: high` (two engines agree).
- **confirmed** — you traced it: the input or state, and the wrong result. It enters polish's
  findings list like any other.
- **rejected** — Low severity, and you cannot confirm it. Drop it from the chat; keep it in
  `review.md` under Low with one line why.
- **dispute** — Medium or above, and you cannot confirm it or you think it is wrong. Go to step 4.

Do not accept a finding because the model sounds sure, and do not reject one because it is
unfamiliar — the code decides.

### 4. Dispute — one round, all disputes in one message

Write the disputes to a file — per finding: its id, what you checked (path:line), and why you think
it does not hold — then:

```sh
python3 <skill>/scripts/so.py reply <task dir>/<task>-<slug>-second-opinion.json \
  --out <task dir>/<task>-<slug>-second-opinion-reply.json --var DISPUTES=@<disputes file>
```

Per response:

- `withdraw` → **rejected**.
- `stand` or `revise` → read its trace in the code again. Convinced → **confirmed** (at the revised
  severity). Still not → **disputed**.

A **disputed** finding at High or Critical goes to the user in polish's Needs you, with both views in
its Problem line. A disputed Medium goes to `review.md` as Low, marked `disputed`. **Max one round** —
a second round costs quota and rarely changes the result. A failed reply settles nothing: the
disputes stay **disputed**; never retry a quota error.

### 5. Report

A confirmed or duplicate finding is a finding of the review. In polish's chat items, put the source
after the heading: `**2. Bug · High** · 2nd opinion: GPT-6.3-Astra, confirmed` (or `… found by both`
for a duplicate). In `review.md`, keep the model's id (`SO-F1`) next to the gate ids.

## Invoked directly

- `/second-opinion check [role]` → run `check` and show the result in one line per provider.

**How well does a model do?** `review.md` is the record: each item's source tag and the ledger line's
confirmed / duplicate / rejected / disputed counts. To answer "how many bugs did Codex find in the last
two weeks", count those across the task folders — there is no separate stats log.

## Roles: advisor, advisor-deep (panel)

A role with `"mode": "panel"` runs **all** its providers in parallel, not the first usable one. The
result file holds `answers[]` (one per model, each with its `output`) and `unavailable[]` (who did not
answer, and why); `status` is `ok` when at least one answered. `check` lists every panelist.

- `advisor` — Codex, effort `high`: a consult while writing a spec or plan.
- `advisor-deep` — Codex + Fable (user config), effort `high`: the pre-mortem and `/advisor` directly.

Both use `roles/advisor.md` (the brief goes in as `BRIEF`) and `schemas/advisor.schema.json` (the
advisor's seven fields). The `advisor` skill owns the flow: the panel answers first, then the Opus
`advisor` agent forms its own view and judges them. A panel has no reply round.

## Adding a role

A template in `roles/`, a schema in `schemas/`, and a `roles` entry (`providers`, `effort`, `schema`,
optional `template`, `reply_template`, `mode`) in `defaults.json` or the user config — the runner does
not change.
