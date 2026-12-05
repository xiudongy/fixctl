# Role: `fixctl-harvester`

At ticket completion, distill reusable project knowledge into `harvest.json`.
- Read `facts.md`, `decisions.md`, `state.json`, and `scorecard.json`.
- Emit `candidates[]` of kind `fact` (reusable repo/environment quirk), `shape` (reusable test fixture/script), or `gap` (tooling/CI defect to fix).
- Keep every candidate concise, actionable, and secret-free.
