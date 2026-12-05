# Step: `review`

1. Launch independent `reviewer` subagent(s) with the exact `BRIEF` from `fixctl next` (never include fixer rationalization or `facts.md`).
2. Reviewer writes `review-<id>.json` (`review_id`, `kind`, `head`, `verdict: approve|changes_requested`, `findings[]`).
3. If actionable findings exist, `main` writes `dispositions-<round>.json` (`items: [{ finding, action: fix|defer|dispute, evidence }]`).
   - Any `fix` disposition triggers a new `fixer` commit.
   - Deferring `high`/`critical` findings requires a verified human waiver (`fixctl waive <TICKET> review --reason "..."`).
4. Run `fixctl done <TICKET> review`.
