# Step: `publish`

1. Run `fixctl publish <TICKET>` (runs deterministic `render` + privacy scan, pushes branch, creates/updates Draft PR, posts issue summary, and **automatically passes the `publish` gate** and marks `DONE`).
2. Follow `fixctl next <TICKET>`. Run harvest only if the returned brief requests it.
