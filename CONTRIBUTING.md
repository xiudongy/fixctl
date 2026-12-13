# Improving fixctl

Keep the everyday entry point `/fixctl <issue>` and the dependency-free CLI.
Explain the bottleneck in each change and include a reproducible test.

- **Agent Autonomy**. Let agents investigate, choose tools, and correct routine failures. Require an objective failure case for a new gate.
- **Evidence Integrity**. Keep the oracle independent. Bind claims to the exact inputs and preserve original evidence for review.
- **Context Efficiency**. Send each role the smallest useful brief with access to original sources. Preserve business constraints and the complete diff.
- **Knowledge Reuse**. Reuse applicable methods and fixtures. Generate fresh data and test current behavior.
- **Minimal Human Intervention**. Ask for product intent, risk acceptance or authority. Recover from reversible failures within the current permissions.
- **Delivery Efficiency**. Measure elapsed time alongside cost. Overlap isolated work and retain every required check.

People decide intent and risk. Agents own engineering judgment. The CLI records state, enforces verifiable invariants and schedules work. Adapters own platform-specific operations and report their results.

Run `uv run pytest`, `uv run ruff check fixctl tests` and `uv run pyright`.
Keep one Adaptive workflow. Test fresh projects, restart, stale inputs and both verification orders.
Explain which human decision, engineering judgment or deterministic check each new behavior belongs to.
