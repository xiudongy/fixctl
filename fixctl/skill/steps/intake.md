# Step: `intake`

1. Run `fixctl intake <TICKET>` (or `fixctl intake <TICKET> --offline --title "..."` for local tickets).
2. `fixctl intake` creates the isolated worktree, locks `base_sha`, writes `preflight.json`, and **automatically passes the `intake` gate**.
3. Run `fixctl next <TICKET>` to proceed directly to `repro`.
