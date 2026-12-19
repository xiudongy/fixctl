"""Reproduce an isolated retry with fixed delays. No network, real reviewer or model usage."""

import contextlib
import io
import json
import statistics
import tempfile
import time
from pathlib import Path

from workload import cli, fix, fixture

ISOLATED = '[verifier]\nisolated_checks=true\nworkers=2\nenvironment_id="calc-v1"\n'


def trial(config: str) -> dict:
    with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()):
        t = fixture(Path(root), config)
        probe = t.artifacts / "repro/run.sh"
        probe.write_text('if test "$FIXCTL_SIDE" = fix; then sleep 1; fi\n' + probe.read_text())
        (t.artifacts / "repro/tests.sh").write_text(
            'sleep 0.5\ntest -f "$FIXCTL_TICKET_DIR/up" && python3 test_calc.py\n'
        )
        cli(t, "verify")
        fix(t)
        begin = time.monotonic()
        with contextlib.redirect_stderr(io.StringIO()):
            cli(t, "verify", ok=False)
        retry = time.monotonic()
        (t.path / "up").touch()
        cli(t, "verify", "--review")
        cli(t, "publish")
        end = time.monotonic()
        probes = len(list(t.artifacts.glob("*/probe.log")))
        assert probes == (2 if config else 3)
        return dict(
            first=round(retry - begin, 3),
            retry=round(end - retry, 3),
            total=round(end - begin, 3),
            probes=probes,
        )


if __name__ == "__main__":
    results = {"default": [], "isolated": []}
    for order in (list(results), list(reversed(results)), list(results)):
        for mode in order:
            results[mode].append(trial(ISOLATED if mode == "isolated" else ""))
    medians = {key: statistics.median(row["total"] for row in rows) for key, rows in results.items()}
    print(json.dumps(dict(median_seconds=medians, trials=results), indent=2))
