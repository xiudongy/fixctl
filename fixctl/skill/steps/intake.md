# Step: `intake`

1. Run `fixctl intake <TICKET>` (or `fixctl intake <TICKET> --offline --title "..."` for local tickets).
2. Confirm `preflight.json`, locked `base_sha`, and the isolated worktree exist.
3. Run `fixctl done <TICKET> intake`.
