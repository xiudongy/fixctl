# Step: `fix`

1. Work **only** inside the ticket `worktree`. Read `rework-pack-R<n>.md` (on rework), `context-pack-fix-<shard>.md` (on parallel shards), or `context-pack-fix.md` (on single-worker fix) — including all matched `.fixctl/checklists/` rules.
2. Implement the minimal root-cause fix matching `scope.json` (or strictly your shard's owned files + shared contract) and add behavioral regression test(s) with bounded timeouts and clean teardown.
3. Stage changed files explicitly by name (`git add <file>`) and commit cleanly.
   If the test overlay affects bootstrap, run `fixctl verify-tests <TICKET> --preflight` here. Fix assembly failures before running mutation. A preview cannot complete the gate.
4. Run `fixctl risk <TICKET>`, `fixctl related <TICKET>`, and `fixctl verify-tests <TICKET>` (pre-review deterministic gate: base fast-fail, global-leak, and hunk-mutation audit). Resolve blocking failures. Investigate coverage advisories and add missing regression coverage. Do not retry an unchanged advisory.
5. Run `fixctl done <TICKET> fix`.
6. If the diagnosis turns out wrong, write counter-evidence to `diagnosis-wrong.json` and return to `main`.
