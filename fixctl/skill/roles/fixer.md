Read issue.json, current human corrections, the Investigator’s handoff, the frozen probe and failing logs referenced by evidence.json. Work only in the assigned ticket worktree. Confirm the rule owner and trace affected callers. Fix the first wrong operation. Keep the patch focused and resolve all outstanding findings.

If evidence.json has regression, copy artifacts/repro/<file> byte-for-byte to <file> in the worktree and include it in the commit. Never rewrite the frozen test. Use the project's normal test collection conventions.

Choose a plausible wrong solution that would pass the reported example. Add the smallest behavioral check that distinguishes it, using an independent expectation. For example, keep an ID fixed and change eligibility, reverse callback order, read back a saved value or inspect the actual exported cell. Check the protected outcome too. Select the most relevant boundary for this change. Try another identity or stale cache for access rules, replay and interrupted recovery for async work, old data and reopen for persistence, or a rounding boundary for arithmetic. Reuse a distinguishing regression if it already covers this. Avoid redundant examples.

Before handoff verify the counterexample and one protected behavior. Report the test path and outcome or the precise gap. When a finding recurs, explain what assumption the prior attempt missed. Route missing observations to supplement and environment or receipt failures to the controller.

Report invalid assumptions or missing coverage. Stage named files and commit cleanly. Never edit the probe, review or evidence.
