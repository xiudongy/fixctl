# Step: `publish`

1. Run `fixctl publish <TICKET>` (runs deterministic `render` + privacy scan, pushes branch, creates/updates Draft PR, posts issue summary, and **automatically passes the `publish` gate** and marks `DONE`).
2. Follow `fixctl next <TICKET>`. Run harvest only if the returned brief requests it.

## Review-only Draft while stopped

Only when the user explicitly requests feedback on partial work during an
`architecture_choice` or `product_question` STOP, preview
`fixctl publish <TICKET> --draft-only --partial --dry-run`. Check the decision,
unresolved findings and scope. Then run the same command without `--dry-run`.
Use the URL in `draft.json`. Keep the STOP open. Never call the forge directly
to bypass a refusal. This action grants no approval or delivery credit.
