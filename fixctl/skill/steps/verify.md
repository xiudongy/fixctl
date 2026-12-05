# Step: `verify`

1. Run `fixctl verify <TICKET>` to execute frozen `ac.json` checks on both `base` (reused when valid on `revise`) and `fix`.
2. Confirm every defect AC is `base=fail` / `fix=pass` and every guard AC is `base=pass` / `fix=pass`.
3. Run `fixctl done <TICKET> verify`.
