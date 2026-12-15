# Step: `publish`

1. Run `fixctl publish <TICKET>`. It checks drift and privacy, applies the configured PR and merge policy and records the result.
2. Report the actual publication receipt and any outstanding checks.

## Review-only Draft while stopped

Only when the user explicitly requests feedback on partial work during an
`architecture_choice` or `product_question` STOP, preview
`fixctl publish <TICKET> --draft-only --partial --dry-run`. Check the decision,
unresolved findings and scope. Then run the same command without `--dry-run`.
Use the URL in `draft.json`. Keep the STOP open. Never call the forge directly
to bypass a refusal. This action grants no approval or delivery credit.
