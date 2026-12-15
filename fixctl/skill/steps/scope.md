# Step: `scope`

1. Read `context-pack-scope.md` if present (pre-built 2-hop callers + matched checklists from `diagnosis.json`), then run `fixctl scan <TICKET> --pattern "<regex>"` for any remaining sibling defect sites.
2. Keep `scope.json` concise (`<= 32 KB`): record key decisions, target functions/files, and planned tests — **never write prose code**.
   - Classify each hit (`label: same|related|false_positive`, `action: fix_here|follow_up_issue|none`).
   - Record `fix_plan` (`file`, `line`, `sha`, `change`, or `new_file: true` for brand-new files) plus any `guard_acs`.
   - For multi-domain T2/T3 fixes (`>3` files across independent modules), optionally define disjoint parallel `shards`: `[{ "id": "backend", "files": [...], "contract": "...", "tier": "high|medium" }]` with zero file overlap so `fixctl next` dispatches parallel `fixer` workers.
   - If the repository has matching checklists in `.fixctl/checklists/`, check them before finalizing `scope.json`.
3. For action `investigate`, return the plan to main now. The remaining steps apply to recovery.
   Run `fixctl lint <TICKET> scope` to pre-verify size, shard disjointness, and citations without incurring gate failures.
4. If `fixctl next <TICKET>` issues a plan review (`ACTION: review_plan`), delegate to `reviewer` without passing `facts.md` (round 2+ automatically uses a compact delta pack).
5. Run `fixctl done <TICKET> scope`.
