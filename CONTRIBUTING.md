# Improving fixctl

Keep three project commands, four ticket commands and a dependency-free runtime. A new deterministic check needs an observed failure, an executable regression and a recovery path. Keep engineering judgment in the skill. Never infer verification from prose.

Run `uv run pytest`, `uv run ruff check fixctl tests tools` and `uv run pyright`. Check [the evidence contract](docs/TECH-DESIGN.md) for measurement commands. Include code size, what changed for the operator and any verification limits in the PR.
