# Step: `scope`

1. Run `fixctl scan <TICKET> --pattern "<regex>"` to find sibling defect sites across the repository/monorepo.
2. Keep `scope.json` concise (`<= 32 KB`): record key decisions, target functions/files, and planned tests — **never write prose code**.
   - Classify each hit (`label: same|related|false_positive`, `action: fix_here|follow_up_issue|none`).
   - Record `fix_plan` (`file`, `line`, `sha`, `change`, or `new_file: true` for brand-new files) plus any `guard_acs`.
   - If the repository has matching checklists in `.fixctl/checklists/`, check them before finalizing `scope.json`.
3. Run `fixctl lint <TICKET> scope` to pre-verify size and citations without incurring gate failures.
4. If `fixctl next <TICKET>` issues a plan review (`ACTION: review_plan`), delegate to `reviewer` without passing `facts.md` (round 2+ automatically uses a compact delta pack).
5. Run `fixctl done <TICKET> scope`.
