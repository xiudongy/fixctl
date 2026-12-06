# Step: `fix`

1. Work **only** inside the ticket `worktree`. Read `context-pack-fix.md` if present (2-hop callers, shared state map, and matched domain checklists).
2. Implement the minimal root-cause fix matching `scope.json` and add behavioral regression test(s) with bounded timeouts and clean teardown.
3. Stage changed files explicitly by name (`git add <file>`) and commit cleanly.
4. Run `fixctl risk <TICKET>`, `fixctl related <TICKET>`, and `fixctl verify-tests <TICKET>` (deterministic base fast-fail, global-leak, and hunk-mutation audit).
5. Run `fixctl done <TICKET> fix`.
6. If the diagnosis turns out wrong, write counter-evidence to `diagnosis-wrong.json` and return to `main`.
