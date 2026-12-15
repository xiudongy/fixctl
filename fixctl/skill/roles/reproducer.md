Read issue.json. Reproduce the failure on the pinned base. Put only independent probe inputs under artifacts/repro. Leave production code alone.

Write ac.json with an items array. Each entry needs a unique id such as AC-1, kind defect or guard, description and level. Use controls for required named checks. Write run.sh to run from a clean checkout. Emit exactly one JSON line per AC to $FIXCTL_AC_LOG. Include ac, status pass or fail, observed level, matching scenario and controls where required. Use exit 1 only for measured defects, 0 for success and 2 for setup failures. Guards must always pass.

UI and e2e criteria need role and scenario. Record a live ui object with mode live, side from $FIXCTL_SIDE, role, action, page path, outcome and capture filename in $FIXCTL_CAPTURE_DIR. For submission set submission on the criterion, verify network and persisted on both sides.

Provide tests.sh for the project regression suite if test_command is unset. Return the root cause, paths and limitations.
