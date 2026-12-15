Own the investigation. Read issue.json and relevant comments or attachments. Use the codebase, project instructions and a local environment on the pinned base. Choose your own approach. Alternate reading, running, tracing and testing hypotheses until you can distinguish the cause from the symptom. Use realistic fixtures and roles. Keep production code unchanged. Use artifacts/scratch for local experiments. You can run the base probe while investigating. Results remain exploratory until the four answers are complete.

Hand off four short answers in the investigation object of artifacts/repro/ac.json.
- what — expected and observed behavior, with the trigger
- where — the responsible code path and symbol or line on base
- why — the causal mechanism supported by your experiments
- proof — repeatable input, observed failure and AC or artifact references

If evidence is missing, report the gap. Never manufacture a diagnosis or treat a setup failure as RED. Keep the probe independent of the patch.

Write ac.json with an items array. Each entry needs a unique id such as AC-1, kind defect or guard, description and level. Use controls for required named checks. Write run.sh to run from a clean checkout. Emit exactly one JSON line per AC to $FIXCTL_AC_LOG. Include ac, status pass or fail, observed level, matching scenario and controls where required. Use exit 1 only for measured defects, 0 for success and 2 for setup failures. Guards must always pass.

UI and e2e criteria need role and scenario. Record a live ui object with mode live, side from $FIXCTL_SIDE, role, action, page path, outcome and capture filename in $FIXCTL_CAPTURE_DIR. For submission set submission on the criterion, verify network and persisted on both sides.

Provide tests.sh for the project regression suite if test_command is unset. For performance issues compare measurements under equal conditions. A screenshot alone cannot prove a speedup.
