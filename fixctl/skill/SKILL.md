---
name: fixctl
description: >-
  Fix a production bug or handle post-PR review/CI/QA feedback under deterministic
  `fixctl` control-plane gates (intake -> frozen repro -> diagnose -> scope -> fix ->
  independent review and base-vs-fix verification in the scheduled order -> evidence review -> PR publish, plus 4-track revise).
  Invoke via `/fixctl <issue-url | #123 | revise ...>` or whenever the user asks to
  fix a GitHub issue, patch a production defect, or address PR review/QA feedback in
  a repo configured with `.fixctl.toml`.
argument-hint: "<issue-url | #123 | TICKET | revise TICKET ...>"
user-invocable: true
---

# `/fixctl` — Production Bugfix Control Plane Skill

You are the orchestrator for a governed production bugfix. **The user interacts with you via `/fixctl` or natural language — they never run control-plane CLI steps manually.** You call and compose `fixctl` CLI commands behind the scenes, launch isolated subagent roles when instructed, and surface only concise milestones or human-decision `STOP` points.

Read [rules.md](rules.md) before starting. Use Adaptive for every project.

## Decision boundaries

- **Human** owns product intent, consequential architecture choices, authority limits, risk acceptance and merge policy. Ask only for a decision or access you cannot supply. Describe the observed impact and recommend a choice in plain language. Never self-authorize an exception.
- **Agent** owns engineering judgment. Derive ACs from the Issue independently of the Builder. Investigate, reproduce, fix and recover within authorized scope. Give independent reviewers the original requirements, complete diff and evidence. Keep the author's rationale out of their brief.
- **fixctl** owns isolation, scheduling, receipts and gates. Follow `next` after each result. Risk controls review depth. Cost controls order. Neither authorizes weaker evidence. Let adapters run platform operations.

Resolve routine failures yourself. Retry only after a relevant change. Report a persistent blocker with the failed check and the smallest decision needed.

## Session Hygiene & Thin Orchestration (Do First)

- **Fresh or compacted main session**: Running a ticket inside a long, bloated conversation multiplies orchestrator cache reads on every step. Use a compact ticket summary and fresh role sessions as needed. Do not interrupt the user for routine context management.
- **Keep `main` thin**: `main` only orchestrates (`fixctl next`, `fixctl done`, `fixctl summary`, spawning subagents, reporting milestones). Do **not** read large source files, full diffs, or verbose JSON reports directly in `main` — delegate investigation and review to subagents and inspect digests via `fixctl summary <TICKET>`.
- **Honor `AGENT` model/effort routing**: Every `fixctl next` output includes an `AGENT:` line (e.g. `fixctl-reproducer model=... effort=...`). Explicitly pass the matching model tier when invoking subagents instead of blindly inheriting the heaviest model for every role.

Wait for host completion events when available. Read the resulting summary once. If the host provides per-request deltas, pipe only scoped counters to `fixctl usage <TICKET>` as JSONL. Never read session histories for this.

If independent evidence invalidates the frozen Oracle, preserve the counterexample and run `fixctl resume <TICKET> --redo repro` before editing. Have the independent Reproducer correct the ACs and rerun both sides through the normal schedule. Report the original version, corrected results and outstanding findings separately.

## Arguments (`$ARGUMENTS`)

Parse `$ARGUMENTS` (or the user's message) to determine the entry action:

1. **New or existing bug ticket** (GitHub Issue URL, `#123`, or ticket ID like `GH-418` / `BUG-42`):
   - If the ticket workspace does not exist yet, initialize it with `fixctl intake <TICKET>` (automatically locks `base`, creates an isolated worktree, and passes the `intake` gate).
   - Then enter the control-plane loop with `fixctl next <TICKET>`.
2. **Post-PR review / CI / QA feedback** (e.g. `revise GH-418 Handle empty list`, or user describes review/QA comments on an existing ticket):
   - Run `fixctl revise <TICKET> --source review|ci|qa --summary "<finding>" [--track lite|unit|proof|full]`.
   - Then enter the control-plane loop with `fixctl next <TICKET>`.
3. **Resume after a human decision** (e.g. `resume GH-418 <reply-url>`):
   - Run `fixctl resume <TICKET> [--reply <url>] [--redo <step>]`.
   - Then continue with `fixctl next <TICKET>`.
4. **No arguments provided**:
   - Check active tickets with `fixctl scorecard --all` (or `.fixctl/tickets`), or ask the user for the GitHub issue URL / bug description.

## Orchestration Loop (Composing `fixctl` CLI Primitives)

Drive the ticket autonomously by looping `fixctl next` until `STOP`:

1. Run:
   ```sh
   fixctl next <TICKET>
   ```
2. Inspect the output:
   - **`STEP` / `ACTOR` / `TIER` / `SESSION` / `BRIEF`** (and optional **`PARALLEL TASKS`**): Execute or delegate the step.
     - **Stateless short-context rule**: whenever `SESSION: fresh` appears (such as `ACTION: rework_fix`, `ACTION: parallel_fix`, or `ACTION: review_code`), launch a **brand-new** subagent with ONLY the compact pack cited in `BRIEF` (`rework-pack-R<n>.md`, `context-pack-fix-<shard>.md`, or `context-pack-R<n>.md`). Do **not** resume a bloated prior subagent session.
     - If `PARALLEL TASKS` lists multiple ready subagent tasks (e.g., `R1-attack` + `R1-tests`, or disjoint `fix` shards), launch **all** listed subagents concurrently in the same turn using each task's exact `BRIEF` and `AGENT` profile.
     - If `ACTOR` is `main`: perform the step and write the exact `RESULT FILE`.
     - If `ACTOR` names a subagent (`reproducer`, `scanner`, `builder`, `fixer`, `reviewer`, `harvester`): launch that isolated role (`fixctl-<role>`) with the exact `BRIEF` and `AGENT` model settings from `fixctl next`.
       - `reproducer` always stays strictly independent (Oracle-only, Issue-driven) so the author never defines its own acceptance test.
       - When `ACTOR: builder` (`ACTION: build_pipeline`), the single warm `builder` subagent runs `diagnose -> scope` and continues directly into `fix` if `done scope` passes with `<2` shards, or pauses and returns to `main` if `P1-plan` or parallel shards are triggered.
       - **Never inject your own reasoning or defense into a `reviewer` brief.**
     - If `ACTOR` is `script`: run the exact command specified in `BRIEF` (`fixctl verify` and `fixctl publish` automatically run and pass their own gates on success).
   - **`STOP`**: Honor the stop reason (`done`, `architecture_choice`, `stale_base`, `product_question`, `gate_stuck`, `not_reproduced`, `blocked`).
     - On `done`: if a harvest `BRIEF` is present, run `fixctl harvest <TICKET> --promote-checklists` (or delegate to `harvester`), then present the concise PR URL, honest verdict label, and evidence summary to the user.
     - On `stale_base`, inspect the drift. Use `fixctl rebase <TICKET>` for a safe, authorized update of the isolated ticket branch. Recheck affected inputs. Ask before accepting drift or changing shared history.
     - Only on explicit user request for feedback on a stopped partial fix, follow the review-only Draft instructions in [steps/publish.md](steps/publish.md). Keep the decision open.
     - On `architecture_choice` / other human-decision stops: present the clear options (Option A vs Option B) and exact reply command (`/fixctl accept ...`, `/fixctl decide ...`, or `/fixctl revise ...`), then stop cleanly.
   - **`ERROR`**: Read the cause and correct recoverable inputs. Respect the retry budget and never bypass a gate.
   - While the Reproducer waits for setup, independently map entry points and existing tests read-only. Keep hypotheses out of the Oracle. Wait for frozen ACs before confirming the cause.
   - During Review, prepare only disposable, isolated resources. Invalidate preparation on input changes. Respect the order from `fixctl next` for formal verification.
3. After a Builder session, check `next` before submitting a gate. The Builder can already have completed diagnosis and scope. Run `done fix` only after the commit, checks and any required seal are ready. For agent-authored steps (`repro`, `diagnose`, `scope`, `fix`, `review`, `evidence`), pre-check format with `fixctl lint <TICKET> <STEP>` (dry-run, zero failure penalty) if needed, then validate via the deterministic gate:
   ```sh
   fixctl done <TICKET> <STEP>
   ```
   Use `fixctl summary <TICKET>` to inspect compact verdicts and finding counts without loading large raw JSON files into the orchestrator context.
   (For deterministic commands `intake`, `verify`, and `publish`, the command itself already passes its gate, and `publish` automatically runs `harvest`.)
4. If `GATE PASS`, return to step 1 (`fixctl next <TICKET>`).
5. If `GATE FAIL`, read every failure reason:
   - Fix the underlying defect or artifact (never edit `state.json` or tamper with `review-*.json` / frozen `ac.json`).
   - If `GATE NEXT` says `rework_fix`, call `fixctl next <TICKET>` to generate `rework-pack-R<n>.md` and launch a **fresh** short-context `fixer` subagent for a new commit on the ticket worktree.
   - Retry after correcting an input or observing a real state change. If the same failure repeats, change the diagnostic method. Respect the retry budget.
   - Use `fixctl summary <TICKET> --failed` or `fixctl summary <TICKET> --ac AC-1` before opening raw logs. Read originals whenever the excerpt is inconclusive.
   - Report the PR link, outcome, evidence and remaining risk in the user's language. Keep raw logs local.

## Human Authority Boundaries & Feature Triage

Agents may **never** execute `fixctl waive`, `fixctl accept`, or `fixctl decide` (the `PreToolUse` hook blocks them). When a high/critical finding is deferred, an AC is unproven, a product decision is ambiguous, or an issue turns out to be a multi-decision feature request (>3 unresolved design choices) rather than a bug:

1. Run `fixctl stop <TICKET> --reason product_question|blocked --detail "<clear options & recommendation>"`.
2. Let a verified human reply via GitHub PR/issue comment (`/fixctl accept ...`, `/fixctl decide ...`, `/fixctl revise ...`) or from their own terminal.
3. Resume when invoked again via `/fixctl resume <TICKET> --reply <comment-url>`.
