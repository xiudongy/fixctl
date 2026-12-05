# Step: `fix`

1. Work **only** inside the ticket `worktree`.
2. Implement the minimal root-cause fix matching `scope.json` and add regression test(s).
3. Stage changed files explicitly by name (`git add <file>`) and commit cleanly.
4. Run `fixctl risk <TICKET>` and `fixctl related <TICKET>`.
5. Run `fixctl done <TICKET> fix`.
6. If the diagnosis turns out wrong, write counter-evidence to `diagnosis-wrong.json` and return to `main`.
