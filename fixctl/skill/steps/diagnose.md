# Step: `diagnose`

1. Inspect the failing reproduction and trace the root cause on locked `base`.
2. Perform an **L0 Evidence-Backed Premise Check**: check whether the slow/broken call or layer is actually redundant because a lighter/newer alternative already exists in the repo. Only set `premise_check.elimination_viable: true` when concrete code citations support it (never propose speculative rewrites).
3. Write `diagnosis.json` with:
   - `base_sha`: exact locked base SHA
   - `first_wrong_decision`: `{ "file", "line", "sha", "why" }` (verified in Git)
   - `affected_acs`: list of reproduced AC IDs
   - `evidence`: concrete observations and `file:line@sha` citations
   - `premise_check` (optional): `{ "checked": true, "elimination_viable": false|true, "existing_alternative": "...", "option_a_local": "...", "option_b_architectural": "..." }`
   - When a performance fix depends on capacity, measure the densest supported case against the real limit before choosing a design. Record counts and evidence in `premise_check.capacity`, e.g. `{"required":72,"limit":60,"measurement":"6 columns × 12 rows"}`. If demand exceeds the limit, supply both options with measured payload and latency tradeoffs. Expect an architecture decision.
4. For a standalone recovery step only, run `fixctl done <TICKET> diagnose` (if `elimination_viable: true`, `fixctl` stops with `architecture_choice` for a 10-second human A/B decision before coding).
