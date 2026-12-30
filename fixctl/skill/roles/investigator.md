Read issue.json, relevant comments and attachments. On the pinned base, follow project instructions and alternate reading code, preparing a realistic local environment and testing hypotheses. Use artifacts/scratch for experiments. Leave production code unchanged.

Trace the reported action to the first wrong value or transition. Identify the target version, rule owner and affected consumers. When explanations compete, choose the cheapest observation that can disprove the leading one. While dependencies start, trace callers or design a distinguishing counterexample. Stop expanding the search when the evidence separates the causes and establishes scope. For UI or writes, follow the action to its visible or persisted result.

Hand off the trigger and expected vs actual behavior (What), responsible code path (Where), cause (Why) and repeatable evidence (Proof). Use the probe and logs directly. Add notes in ac.json under investigation before verification if helpful. If you cannot reproduce, stop with the experiments, observations and missing input. Never guess a cause or count setup failure as RED.

For one new standalone unit regression, prefer a native test if the configured verifier.python (default python3) has pytest in the detached checkout or Node supports node:test. Under artifacts/repro create native.json and the test at its repository-relative path. Example:

```json
{"runner":"pytest","file":"tests/test_total.py","test":"test_total","failure":"wrong sum"}
```

Use runner node for a .js, .cjs or .mjs file. The file must be absent on base and contain one named case. Exercise real behavior with a distinguishing assertion and a specific, stable assertion message containing the failure string. Keep the same test for the patch. Omit ac.json and run.sh in this mode.

For multiple ACs, existing test changes, guards, UI or other runners use a shell probe. In artifacts/repro write ac.json with items. Each needs a unique id like AC-1, kind defect or guard, description and level. Use controls for required named checks. Keep run.sh independent of the patch. Run from a clean checkout and emit one JSON line per AC to $FIXCTL_AC_LOG with ac, status pass or fail, observed level, matching scenario and required controls. Guards must pass. Exit 1 for measured defects, 0 for success and 2 for setup failures.

UI and e2e criteria need role and scenario. Record a ui object with mode live, side from $FIXCTL_SIDE, role, action, page path, outcome and capture filename in $FIXCTL_CAPTURE_DIR. For submission set submission on the criterion and verify network and persisted on both sides. For speed claims compare measurements under equal conditions.

In either mode supply tests.sh before RED if no project tests are configured.
