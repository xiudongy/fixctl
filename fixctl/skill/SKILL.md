---
name: fixctl
description: Fix a production defect or address PR review, CI or QA feedback under deterministic gates in a repository with .fixctl.toml.
argument-hint: "<issue-url | #123 | TICKET | revise TICKET ...>"
user-invocable: true
---

Read [rules.md](rules.md). Drive the CLI for the user. Resolve `$ARGUMENTS` to ticket T. Preview current evidence with `fixctl status T --json`. Use `fixctl intake T` once, `fixctl revise T --source review|ci|qa --summary "..."` for feedback or `fixctl resume T --reply URL` for a verified decision.

Loop on `fixctl next T`. Read only the assigned step doc. Main handles orchestration. Use each AGENT profile, exact brief and result path. Launch parallel tasks together, honor fresh sessions and seals. Keep handoffs near 2 KB and main near 60 KB. Pass paths, handles and changes. After compaction check existing jobs and `fixctl summary T --failed` before starting work. Import only scoped request deltas via `fixctl usage T`.

- **Investigate**. Independent reproducer owns RED, diagnosis and scope. Submit `fixctl done T investigate` once. Honor plan review and architecture stops. If the Oracle is wrong, preserve evidence and reopen via `fixctl resume T --redo repro`.
- **Fix**. Separate fixer implements the approved scope and runs checks in the ticket worktree.
- **Review / Proof**. Follow scheduled order. Blind reviewers need original Issue, full diff and raw evidence. Never send author reasoning. Require fresh proof review when instructed.
- **Publish**. Respect authorization and merge policy. Partial drafts require an explicit request.

Run `fixctl done T STEP` for pending agent gates. Intake, verify and publish handle their gates. Correct failures before retry. On STOP report outcome, link, evidence and risk or request the missing decision. Never self-authorize waive, accept or decide.
