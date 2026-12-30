"""Run a new regression file on both revisions using the project's own runtime."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fixctl.errors import Blocked
from fixctl.store import Record, git, read, require, sha

# These small adapters run inside the project runtime. Don't import project dependencies
# into the controller. Capture structured runner events, never infer failures from stdout.
PYTEST_IMPORT_ERROR = 86  # Outside pytest's own exit codes.
_PYTEST = f"""
import json, pathlib, sys
try:
    import pytest
except ImportError as exc:
    print(exc, file=sys.stderr)
    sys.exit({PYTEST_IMPORT_ERROR})

class Results:
    def __init__(self):
        self.phases = {{"setup": [], "call": [], "teardown": []}}

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_makereport(self, item, call):
        report = (yield).get_result()
        exc = call.excinfo
        row = dict(outcome=report.outcome, xfail=hasattr(report, "wasxfail"), failed=exc is not None)
        if call.when == "call":
            row.update(file=str(item.path), name=item.name, count=item.session.testscollected,
                       assertion=str(exc.value) if exc and exc.errisinstance(AssertionError) else None)
        self.phases[call.when].append(row)

results = Results()
code = pytest.main(["-p", "no:cacheprovider", "-q", "--", sys.argv[1]], plugins=[results])
pathlib.Path(sys.argv[2]).write_text(json.dumps(results.phases))
sys.exit(code)
"""

_NODE = """
const fs = require('node:fs');
module.exports = async function* (events) {
  for await (const { type, data } of events) {
    if (type === 'test:pass' || type === 'test:fail') {
      const error = data.details?.error;
      const skipped = 'skip' in data || 'todo' in data;
      if (data.details?.type === 'suite' && !skipped &&
          (type === 'test:pass' || error?.failureType === 'subtestsFailed')) continue;
      const row = {file:data.file, name:data.name, failed:type === 'test:fail', skipped,
        assertion:error?.failureType === 'testCodeFailure' && error.cause?.code === 'ERR_ASSERTION'
          ? error.cause.message : null};
      fs.appendFileSync(process.env.FIXCTL_NATIVE_RESULTS, JSON.stringify(row)+'\\n');
      yield JSON.stringify(row)+'\\n';
    } else if (type === 'test:stdout' || type === 'test:stderr') {
      yield data.message;
    }
  }
};
"""


def specification(repro: Path) -> Record:
    spec = read(repro / "native.json")
    require(
        set(spec) == {"runner", "file", "test", "failure"}, "Expected native runner, file, test and failure"
    )
    require(all(isinstance(v, str) and v.strip() for v in spec.values()), "Empty native test field")
    name = spec["file"]
    require(
        re.fullmatch(r"[\w.][\w./-]*", name)
        and all(p and p.lower() not in (".", "..", ".git", ".fixctl") for p in name.split("/")),
        "Use a relative native test file path",
    )
    require(
        (spec["runner"] == "pytest" and name.endswith(".py"))
        or (spec["runner"] == "node" and name.endswith((".js", ".cjs", ".mjs"))),
        "Use pytest with .py or node with .js, .cjs or .mjs",
    )
    source = repro / name
    require(source.resolve() == source and source.is_file(), "Place the native test at repro/<file>")
    return spec


def prepare(
    spec: Record, repro: Path, checkout: Path, folder: Path, side: str, env: dict[str, str], verifier: Record
) -> list[str]:
    name = spec["file"]
    target = checkout / name
    require(target.resolve() == target, "Native test path must not contain links")
    tracked = git(checkout, "--literal-pathspecs", "ls-files", "--", name)
    if side == "base":
        require(not tracked and not target.exists(), "Use a new regression file absent on base")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write((repro / name).read_bytes())
    else:
        require(
            tracked
            and sha(target) == sha(repro / name)
            and git(checkout, "rev-parse", "HEAD:" + name)
            == git(checkout, "hash-object", "--no-filters", "--", name),
            "Commit the unchanged native regression file on the patch",
        )
    output = folder / "native.log"
    if spec["runner"] == "pytest":
        return [*verifier.get("python", ["python3"]), "-c", _PYTEST, name, str(output)]
    reporter = folder / "reporter.cjs"
    reporter.write_text(_NODE)
    env["FIXCTL_NATIVE_RESULTS"] = str(output)
    return ["node", "--test", "--test-reporter=" + reporter.as_uri(), name]


def pytest_unavailable() -> Blocked:
    return Blocked(
        "PYTEST_UNAVAILABLE",
        "Cannot launch Python or import pytest",
        "Check verifier.python and install pytest in the detached checkout environment.",
    )


def collect(spec: Record, repro: Path, checkout: Path, folder: Path, side: str) -> None:
    target = checkout / spec["file"]
    require(
        target.resolve() == target and sha(target) == sha(repro / spec["file"]),
        "Native test changed during execution",
    )
    if side == "base":
        target.unlink()
    output = folder / "native.log"
    require(output.is_file() and not output.is_symlink(), "Missing native test events. Inspect probe.log")
    failed = side == "base"
    if spec["runner"] == "pytest":
        phases = json.loads(output.read_bytes())
        calls = phases["call"]
        passed = dict(outcome="passed", xfail=False, failed=False)
        # A retry can confirm an observation, never erase a different outcome.
        require(
            calls
            and phases["setup"] == phases["teardown"] == [passed] * len(calls)
            and all(call == calls[0] for call in calls)
            and calls[0]["count"] == 1
            and not calls[0]["xfail"]
            and calls[0]["outcome"] == ("failed" if failed else "passed"),
            "Expected one consistent pytest case without skip or xfail",
        )
        row = calls[0]
    else:
        rows = [json.loads(line) for line in output.read_bytes().splitlines()]
        require(
            len(rows) == 1 and not rows[0]["skipped"],
            "Expected one executed node:test case without skip or todo",
        )
        row = rows[0]
    require(
        row["name"] == spec["test"] and row["file"] == str(target) and row["failed"] is failed,
        "Unexpected native test identity or outcome",
    )
    require(
        not failed or spec["failure"] in (row["assertion"] or ""),
        "Expected native assertion failure was not observed",
    )
    with (folder / "ac.jsonl").open("x") as ac:
        print(json.dumps(dict(ac="AC-1", level="unit", status="fail" if failed else "pass")), file=ac)
