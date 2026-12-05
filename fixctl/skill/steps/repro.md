# Step: `repro`

1. Read `preflight.json` and define concrete Acceptance Criteria in `ac.json` (`AC-1`, `AC-2`, ...; `kind: "defect"` or `"guard"`).
2. Author a minimal reproduction (`repro/run.sh` emitting `ac.jsonl` lines, or a failing regression test run via configured `test_cmd`).
3. Record environment/setup quirks in `facts.md` (<= 60 lines, <= 6 KB).
4. Run `fixctl verify <TICKET> --side base` and confirm every active defect AC **FAILS (RED)** on locked `base`.
5. Run `fixctl done <TICKET> repro` to freeze `ac.json` and check digests.
