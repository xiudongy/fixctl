# Step: `publish`

1. Run `fixctl publish <TICKET>` (runs deterministic `render` + privacy scan, pushes branch, creates/updates Draft PR, posts issue summary, and **automatically passes the `publish` gate** and marks `DONE`).
2. Run `fixctl harvest <TICKET>` to capture reusable `facts`, `shapes`, and `gaps`.
