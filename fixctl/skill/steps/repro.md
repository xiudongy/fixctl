# Step: `repro`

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
3. Record environment/setup quirks in `facts.md` (aim for 60 lines or 6 KB, retain essential details).
4. Run `fixctl verify <TICKET> --side base` and confirm every active defect AC **FAILS (RED)** on locked `base`.
   Verify the actual assertion failure in the log. Check that every guard passes and each AC meets its required level. Correct the script or environment and rerun base before freezing. Never relabel a unit run as UI proof.
5. Run `fixctl done <TICKET> repro` to freeze `ac.json` and check digests.
