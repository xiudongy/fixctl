# Step: `fix`

1. Work only inside the ticket worktree. Read scope.json and the referenced facts. For rework, inspect the original review and dispositions or the failed verification logs.
2. Fix the root cause and add behavioral regression tests with bounded timeouts and clean teardown.
3. Stage changed files explicitly by name (`git add <file>`) and commit cleanly.
   If the test overlay affects bootstrap, run `fixctl verify-tests <TICKET> --preflight` here. Fix assembly failures before running mutation. A preview cannot complete the gate.
4. Run `fixctl related <TICKET>` and `fixctl verify-tests <TICKET>` (pre-review deterministic gate: base fast-fail, global-leak, and hunk-mutation audit). Resolve blocking failures. Investigate coverage advisories and add missing regression coverage. Do not retry an unchanged advisory.
5. Run `fixctl done <TICKET> fix`.
6. If the diagnosis turns out wrong, write counter-evidence to `diagnosis-wrong.json` and return to `main`.
