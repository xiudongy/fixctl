# Step: `verify`

1. Run `fixctl verify <TICKET>` to execute frozen `ac.json` checks on both `base` (reused when valid on `revise`) and `fix`.
2. When all defect ACs are `base=fail` / `fix=pass` and all guard ACs are `base=pass` / `fix=pass`, `fixctl verify` **automatically passes the `verify` gate**.
3. Run `fixctl next <TICKET>` to proceed to `publish`.
