# Step: `publish`

1. Run `fixctl render <TICKET>` (runs mandatory deterministic secret/privacy check and writes `render/pr_body.md` and `render/issue_comment.md`).
2. Run `fixctl publish <TICKET>` to push the fix branch, open/update the Draft PR, and post the verified issue summary.
3. Run `fixctl done <TICKET> publish`.
4. Run `fixctl harvest <TICKET>` to capture reusable `facts`, `shapes`, and `gaps`.
