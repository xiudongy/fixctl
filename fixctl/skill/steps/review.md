# Step: `review`

1. Launch independent `reviewer` subagent(s) with the exact `BRIEF` from `fixctl next` (when `PARALLEL TASKS` lists multiple reviews, launch them concurrently in one turn; never include fixer rationalization or `facts.md`).
2. Reviewer starts from the pre-built blind navigation pack (`context-pack-R<n>.md`, which includes 2-hop callers/state map and `test-quality.json`) while remaining free to inspect any file in the worktree, then writes `review-<id>.json` (`review_id`, `kind`, `head`, `verdict: approve|changes_requested`, `findings[]`).
   - For a `combined` or `tests` review with an assigned `evidence_digest`, inspect the frozen script, original RED, fix results, guards, logs and applicable UI evidence. Include the exact digest only after checking the proof. Record gaps as findings.
   - If proof runs later or the digest changes, follow `next` for [independent evidence review](evidence.md).
3. Link observed AC contradictions with an explicit `ac` ID on the finding. A linked actionable finding requires rework even if deferred. For other actionable findings, `main` writes `dispositions-<round>.json` (`items: [{ finding, action: fix|defer|dispute, evidence }]`).
   - Any `fix` disposition triggers a new `fixer` commit.
   - Deferring `high`/`critical` findings requires a verified human waiver (`fixctl waive <TICKET> review --reason "..."`).
4. Run `fixctl done <TICKET> review`.
