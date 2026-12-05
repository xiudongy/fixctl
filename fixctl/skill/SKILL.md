---
name: fixctl
description: Fix a production defect ticket under deterministic `fixctl` control-plane gates — from intake and frozen reproduction through blind review, base-vs-fix verification, and honest PR publication. Works across TypeScript, Python, Java, Go, and monorepos.
---

# `fixctl` — Production Bugfix Control Plane Skill

You fix one defect ticket. `fixctl` owns the workflow order, gates, risk tiering, and verification verdicts. You never skip steps or declare completion without passing the gate.

Read [rules.md](rules.md) before starting.

## Procedure

1. If the ticket is not initialized yet, run:
   ```sh
   fixctl intake <TICKET>
   ```
   (`fixctl intake` automatically locks `base`, creates the isolated worktree, and passes the `intake` gate.)
2. Run:
   ```sh
   fixctl next <TICKET>
   ```
3. Inspect the output:
   - **`STEP` / `ACTOR` / `TIER` / `BRIEF`**: Execute or delegate the step.
     - If `ACTOR` is `main`, perform the step and write the exact `RESULT FILE`.
     - If `ACTOR` names a subagent (`reproducer`, `diagnoser`, `scanner`, `fixer`, `reviewer`, `harvester`), launch that role in an isolated child context with the exact `BRIEF` from `fixctl next`. **Never inject your own reasoning or defense into a `reviewer` brief.**
     - If `ACTOR` is `script`, execute the exact command specified in `BRIEF` (`fixctl verify` and `fixctl publish` automatically pass their gates on success).
   - **`STOP`**: Follow the stop reason (`done`, `product_question`, `gate_stuck`, `not_reproduced`, `blocked`). If a harvest `BRIEF` is included on `done`, run `fixctl harvest <TICKET>` (or delegate to `harvester`), then end the run.
   - **`ERROR`**: Do not guess or work around the error. Report it and end cleanly.
4. For agent-authored steps (`repro`, `diagnose`, `scope`, `fix`, `review`), run the deterministic gate:
   ```sh
   fixctl done <TICKET> <STEP>
   ```
5. If the gate passes (`GATE PASS`), go back to step 2.
6. If the gate fails (`GATE FAIL`), read every failure reason:
   - Fix the underlying defect or artifact (never edit `state.json` or tamper with `review-*.json` / frozen `ac.json`).
   - If `GATE NEXT` says `rework_fix`, delegate to `fixer` for a new commit on the ticket worktree.
   - Repeat step 4 until `GATE PASS` or `fixctl` issues a `STOP`.

## Incremental Follow-Up Revisions (`revise`)

When PR review, CI, or QA reports an issue after `publish`, do **not** redo intake, repro, or diagnosis if the root cause still holds:

```sh
fixctl revise <TICKET> --source review|ci|qa --summary "<finding>" [--track lite|unit|proof|full]
fixctl next <TICKET>
```

`fixctl` enforces objective diff risk floors (`lite` for test-only, `unit` for scoped non-risk refactor, `proof` for behavior/sensitive-domain changes with reused `base` proof, `full` for schema migrations or new monorepo packages).

## Human Authority Boundaries

Agents may **never** execute `fixctl waive`, `fixctl accept`, or `fixctl decide` (the `PreToolUse` hook blocks them). When a high/critical finding is deferred, an AC is unproven, or a product decision is ambiguous:

1. Run `fixctl stop <TICKET> --reason product_question|blocked --detail "<clear options & recommendation>"`.
2. Let a verified human reply via PR/issue comment (`/fixctl accept ...`, `/fixctl decide ...`, `/fixctl revise ...`) or from their own shell.
3. Resume with `fixctl resume <TICKET> --reply <comment-url>`.
