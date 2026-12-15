# Step: `repro`

For a non-code conclusion check the original issue and write `conclusion.json` with supporting evidence. Include `fixed_by_sha` for `fixed_on_main`. Return to main for review. The steps below apply to code fixes.

1. Read `preflight.json` and define concrete Acceptance Criteria in `ac.json` using the exact `items` schema:
   ```json
   {
     "items": [
       { "id": "AC-1", "kind": "defect", "level": "unit", "description": "Expected behavior that fails on base" },
       { "id": "AC-2", "kind": "guard", "level": "unit", "description": "Existing behavior that must stay passing" }
     ]
   }
   ```
2. Author a minimal reproduction (`repro/run.sh` emitting `ac.jsonl` lines, or a failing regression test run via configured `test_cmd`).
   For a zero count, absence or timing claim, add `"controls":["forced","idle"]` to the AC. Force a known positive on the real target and a known negative. Emit `"controls":{"forced":true,"idle":true}` on the same AC line only when each check actually succeeds. Compare the measurements against independent observations. For pagination, honor requested size, cursor and payload size in the fixture. Exercise typical, dense and mixed layouts.
3. Record environment/setup quirks in `facts.md` (aim for 60 lines or 6 KB, retain essential details).
4. Run `fixctl verify <TICKET> --side base` and confirm every active defect AC **FAILS (RED)** on locked `base`.
   Verify the actual assertion failure in the log. Check that every guard passes and each AC meets its required level. Correct the script or environment and rerun base before freezing. Never relabel a unit run as UI proof.
5. With `investigate`, continue to diagnosis and scope before main submits all three checks. For standalone repro use `fixctl done <TICKET> repro`.

Use a distinct AC ID for each scenario. Copy the exact optional `scenario` value from ac.json to both observations.
For `ui` and `e2e` capture a fresh screenshot under `$FIXCTL_CAPTURE_DIR` for each side.
Include a `ui` object on the AC line like this example for base.

```json
{"ac":"AC-1","scenario":"dense","level":"ui","status":"fail","ui":{"mode":"live","page":"/checkout","role":"member","side":"base","action":"submit","outcome":"wrong sum displayed","capture":"result.png","network":true,"persisted":true}}
```

Use `$FIXCTL_SIDE`. Omit query strings and identifiers. Pin the expected role in ac.json when the workflow depends on permissions. Mark submission ACs with `"submission":true` in ac.json.
Check the real network outcome and persisted state, including expected absence of a write after rejection.
Never claim live proof for a mocked request. Keep captures local and redact sensitive content.
