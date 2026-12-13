# Step: `verify`

1. Run `fixctl verify <TICKET>` to execute frozen `ac.json` checks on both `base` (reused when valid on `revise`) and `fix`.
2. When all defect ACs are `base=fail` / `fix=pass` and all guard ACs are `base=pass` / `fix=pass`, `fixctl verify` **automatically passes the `verify` gate**.
3. Run `fixctl next <TICKET>` and follow the returned action. Review can follow verification. Inspect `fixctl summary <TICKET> --failed` and open the cited local logs for the actual failure cause.
