# Step: `diagnose`

1. Inspect the failing reproduction and trace the root cause on locked `base`.
2. Write `diagnosis.json` with:
   - `base_sha`: exact locked base SHA
   - `first_wrong_decision`: `{ "file", "line", "sha", "why" }` (verified in Git)
   - `affected_acs`: list of reproduced AC IDs
   - `evidence`: concrete observations and `file:line@sha` citations
3. Run `fixctl done <TICKET> diagnose`.
