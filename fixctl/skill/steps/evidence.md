# Independent evidence review

Use the fresh reviewer and exact brief from `fixctl next`. Read the original Issue, ACs, scripts and cited raw logs.
Explain the base failure from the actual business assertion. Check all guards and required proof levels.
Never accept an environment error as RED. Inspect screenshots for UI claims.
Write the assigned JSON with `review_id`, `head`, `kind` set to `evidence`, `evidence_digest`, `verdict` and `findings`.
Approve with an empty findings list or use `changes_requested` with concrete findings.
Run `fixctl done <TICKET> evidence` and follow `fixctl next <TICKET>`.
