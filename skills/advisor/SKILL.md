---
name: advisor
description: Get an independent, deeper read on ONE hard decision from a stronger model before committing to it — consulted by `brainstorming` and `writing-plans` at key moments (a failure/edge-state decision, the author's own hedge, a user-visible `unconfirmed` call, a named risk only partly covered, and a pre-mortem before the gate). Sends a short evidence brief — never the author's reasoning — to a panel of models of other providers (Codex; Fable too for the pre-mortem) through the `second-opinion` runner, then to the read-only `advisor` agent (Opus, max effort), which forms its own view and judges the panel; returns one recommendation to the caller. Read-only; writes nothing. Use when a skill says to consult the advisor, or directly as /advisor <decision>.
---

# Advisor

A second, deeper read at the moments where a wrong call is expensive and invisible until later. The
author keeps the decision; the advisor checks it against the evidence with fresh eyes.

**Independence is the point.** The advisor gets the decision and pointers to evidence — never the
author's reasoning or transcript — so it reads the code and artifacts itself instead of agreeing with a
framing. The Opus advisor is the same model family as the author, so a **panel** of models of other
providers reads the same brief first, each on its own; their blind spots differ from Claude's.

**The judge is the advisor agent, never the author.** The author would pick the answer it already
likes. The advisor agent forms its own view from the evidence first, then reads the panel's answers
and gives the one final answer.

## When to consult

Triggers come from a review of recent tasks: these are the moments where a spec or plan decision later
caused rework or shipped a defect. The approach choice — which looks hardest — never did.

**While writing — the moment one of these appears:**

1. **Failure, invalid-input or lifecycle decision** — what happens when a call fails or input is
   malformed, or what creates and clears new state. Above all a fallback that *fails open* (keeps going
   with defaults) on auth, saved data, or anything the user sees.
2. **Your own hedge** — you are about to write "known risk… if X then Y", "accepted / not fixed", "no
   precedent in the repo", or "cheaper than wiring it". The hedge is the doubt; consult instead of
   writing it down.
3. **`unconfirmed` call on user-visible behaviour** — copy, what is shown or hidden, when a notice
   appears. (`unconfirmed` on scope cuts or internal timing is *not* a trigger — those held up.)
4. **A named risk only partly covered** — the spec/plan names a risk area (persisted state, shared code
   read by many surfaces) but the ACs or tasks cover only some of the places it lives.
5. **A shared-library edit for a single consumer**, or a new abstraction added only for testability.

**Once, before the gate — the pre-mortem** (Medium/Complex tier): before the spec or plan goes to its
review loop, ask "which decision here fails worst, and do the ACs / tasks cover it?" Brief it with the
document path and the Decisions section's ids.

**Never for:**

- Anything reading the code answers — read it yourself.
- Product or scope questions — those go to the user (or become `unconfirmed` in `--agentic`).
- Behaviour you only have from an ADR's or doc's wording, with no discovery fact behind it — the
  advisor would trust the same wording. Observe it instead (`discover`'s behaviour-checker).
- The approach choice when it rests on codebase precedent, an ADR or a backend contract — in every
  task checked it held.

**Cap: 3 consults per phase**, the pre-mortem included. Needing more means the spec is unsettled —
surface that to the user instead.

## How to consult

Two steps, with the template in `advisor-prompt.md`:

1. **Panel.** Write the brief to a file and run the `second-opinion` runner (foreground; a panel takes
   2–4 minutes):

   ```sh
   python3 <second-opinion skill>/scripts/so.py run <role> --cwd <repo> --task <task>-<slug> \
     --var BRIEF=@<brief file> --out <panel file>
   ```

   Role `advisor` (Codex) for a consult while writing; role `advisor-deep` (Codex + Fable) for the
   pre-mortem and for `/advisor` invoked directly. Keep the brief and panel files in
   `.claude/temp/<task>-<slug>/advisor/` (`<n>-brief.md`, `<n>-panel.json`).
2. **Judge.** Dispatch the `advisor` agent — **Agent tool, `subagent_type: advisor`** — with the same
   brief plus the panel file's path. Do not set `model` or `effort` on the call — a value there
   overrides the agent file (`agents/advisor.md`), which sets Opus, `max` effort and read-only tools.

**Panel unavailable** (`status: unavailable`, or the run fails): skip step 1 and dispatch the agent
without a panel line — a plain Opus advisor, as before. Say so in the trace ("panel unavailable:
<reason>"). Some panelists missing: the judge gets the answers that came back.

The brief holds:

- **Decision** — one question, stated so it can be answered.
- **Options** — 2–4, each with its trade-off as you see it (or the single choice you're about to make).
- **Leaning + confidence** — which one and how sure (high / medium / low).
- **Doubt** — exactly what you're unsure about; for a trigger-2 hedge, quote it.
- **Evidence** — paths, not prose: spec/plan/discovery file with `F-n` ids, ADRs, code files and
  symbols. The advisor reads them itself.
- **Constraints** — what can't change (User Technical Notes, binding requirements, ADR guards).

Leave out how you got here. If you need a paragraph to explain your reasoning, the decision is not yet
stated as a question.

## What comes back

The format is fixed in the agent file (`agents/advisor.md`): recommendation, confidence, as many reasons as the decision
needs (often 1–2, each citing its source), the main risk, what the brief missed, whether it needs a
human — and, when a panel ran, a **Panel** line: who agrees and who differs, in one line each.

**What you do with it:**

- **Agree** → decide, and add "settled by: advisor" to that line in the Decisions section (with a
  panel that agreed: "settled by: advisor + panel").
- **Disagree** → you may still decide your way, but tag the decision **`unconfirmed`** with one line on
  the advisor's objection, so it surfaces at the human gate. Never drop an objection silently.
- **Split panel** (the Panel line names a model that differs on the recommendation) → treat the
  dissent as an objection, even when the judge agrees with you: tag the decision `unconfirmed` with one
  line on the dissent, so the human gate sees it.
  `writing-plans --agentic` has no human gate after the plan, so there you ask the user instead.
- **Needs human** → ask the user (interactive, and `writing-plans --agentic`), or record it as
  `unconfirmed` (`brainstorming --agentic` — its spec gate is always human).
- **Premise wrong** (the advisor says the evidence doesn't support the brief) → re-read the evidence
  before deciding anything; the decision changes, not just its wording.

No artifact is written: the answer is for the calling skill, and its trace is the Decisions line.

## When the consult fails

A consult **failed** when the Agent call errors, returns nothing, or returns a reply without all seven
fields (Premise to Needs human). A failed consult settles nothing — never write "settled by: advisor"
from it. A failed **panel** is not a failed consult: the judge runs without it (see "How to consult").

1. **Retry once** after a generic API error, empty output or a partial reply. **Never retry** a usage or
   rate limit — it fails the same way. A call and its retry count as **one** consult toward the cap.
2. **Still failed** → per caller:
   - interactive run, or `/advisor` invoked directly → tell the user and ask: decide without the advisor,
     or wait and consult again;
   - `brainstorming --agentic` → decide, and tag the line `unconfirmed — advisor unavailable` (the spec
     gate shows it);
   - `writing-plans --agentic` → stop and ask the user: no human gate reads the plan after it is saved.
3. **A later consult on the same decision succeeds** → replace the `advisor unavailable` tag with its
   outcome; never leave a stale tag.

## Invoked directly

`/advisor <decision>` from any session: build the same brief from the question and the files the user
names, run the `advisor-deep` panel, dispatch the same subagent, and relay its answer as returned. Ask for the evidence paths if none
are given — an advisor without evidence is just a second opinion from memory.
