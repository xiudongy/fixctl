# Universal Rules for `fixctl` Agents

These rules apply to the orchestrator (`main`) and every subagent (`reproducer`, `scanner`, `builder`, `fixer`, `reviewer`, `harvester`).

## 1. Evidence & Honesty
- Cite code facts on locked `base` using `file:line@sha`. Every citation is verified against Git by `fixctl done diagnose` and `fixctl done scope`.
- Never claim a fix is verified without running `fixctl verify <TICKET>`.
- Never weaken assertions, skip failing tests, or edit `ac.json` after `repro` freezes it.

## 2. Isolation & Git Hygiene
- Edit code **only** inside the ticket's isolated `worktree` (`.fixctl/worktrees/<TICKET>`). Never edit the user's primary working tree.
- Stage files explicitly by name (`git add <file>`). Never run `git add -A` or `git add .`.
- Never force-push, delete remote branches, bypass hooks (`--no-verify`), push directly to `main`/`master`, or merge PRs (`gh pr merge`).

## 3. Role Separation & Agent Seals
- `main` never commits production code or edits `review-*.json`.
- `reviewer` runs blind: never pass `facts.md` or the fixer's justification into a reviewer brief.
- When the runtime enables seals or the project requires them, wait for the host to seal review files and commits before passing the gate. Any post-exit edit fails the gate.

## 4. Context Discipline
- Keep `facts.md` concise (aim for 60 lines or 6 KB): one concrete how-to fact per line (test command quirk, fixture setup, port, pitfall).
- Store all temporary probes, logs, and screenshots inside the ticket directory (`.fixctl/tickets/<TICKET>/`).

## 5. Privacy & Secrets
- Never paste tokens, passwords, private keys, or `.env` values into `summary.json`, PR bodies, or comments. `fixctl render` runs deterministic secret detection before any outbound text is published.
