# Step: `scope`

1. Run `fixctl scan <TICKET> --pattern "<regex>"` to find sibling defect sites across the repository/monorepo.
2. Classify each hit in `scope.json` (`label: same|related|false_positive`, `action: fix_here|follow_up_issue|none`) and record `fix_plan` (`file`, `line`, `sha`, `change`) plus any `guard_acs`.
3. If `fixctl next <TICKET>` issues a plan review (`ACTION: review_plan`), delegate to `reviewer` without passing `facts.md`.
4. Run `fixctl done <TICKET> scope`.
