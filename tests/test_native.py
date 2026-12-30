"""Regression files must prove the expected failure and survive into the commit."""

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from workload import cli, fixture

from fixctl.decision import observe
from fixctl.store import git, write

PY = """from calc import add
def test_total():
    assert add(2, 3) == 5, 'wrong sum'
"""
JS = """const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
test('adds', () => assert.match(readFileSync('calc.py','utf8'), /a\\+b/, 'wrong sum'));
"""


@pytest.fixture
def native_ticket(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    t = fixture(tmp_path, "test_command=\"python3 -c 'from calc import add; assert add(2,0)==2'\"\n")
    repro = t.artifacts / "repro"
    for filename in ("run.sh", "tests.sh", "ac.json"):
        (repro / filename).unlink()
    (repro / "tests").mkdir()
    return t


def prepare(t, runner="pytest", content=None, **change):
    repro = t.artifacts / "repro"
    spec = dict(runner=runner, file="tests/test_total.py", test="test_total", failure="wrong sum")
    if runner == "node":
        if not shutil.which("node"):
            pytest.skip("Node unavailable")
        spec.update(file="tests/total.test.cjs", test="adds")
    (repro / spec["file"]).write_text(content or (PY if runner == "pytest" else JS))
    write(repro / "native.json", spec | change)
    return spec["file"]


def patch(t, file):
    (t.wt / "calc.py").write_text("def add(a,b): return a+b\n")
    (t.wt / "tests").mkdir()
    shutil.copy(t.artifacts / "repro" / file, t.wt / file)
    git(t.wt, "add", "calc.py", file)
    git(t.wt, "commit", "-m", "fix with test")


@pytest.mark.parametrize("runner", ["pytest", "node"])
def test_native_delivery(native_ticket, runner):
    t = native_ticket
    content = None
    if runner == "node":
        content = JS.replace("test('adds'", "test.describe('calculator', () => { test('adds'") + "});"
    name = prepare(t, runner, content)
    cli(t, "verify")
    assert observe(t)["red"] and not (t.wt / name).exists()
    patch(t, name)
    cli(t, "verify", "--review")
    cli(t, "publish")
    assert observe(t)["task"] == "done"
    assert len(list(t.artifacts.glob("*/native.log"))) == 2
    assert len(list(t.artifacts.glob("*/tests-0.log"))) == 1
    (t.wt / name).write_text("# weakened")
    git(t.wt, "commit", "-am", "modify")
    cli(t, "verify", ok=False)
    assert not observe(t)["green"]


@pytest.mark.parametrize(
    "content,change",
    [
        (PY, {"test": "other"}),
        (PY, {"failure": "something else"}),
        (PY, {"file": "../bad.py"}),
        (PY, {"file": "/tmp/test_total.py"}),
        (PY, {"file": ".git/file.py"}),
        ("def test_total(): raise ValueError('wrong sum')", {}),
        ("def test_total(): pass", {}),
        ("import pytest\ndef test_total(): pytest.skip('wrong sum')", {}),
        ("import pytest\n@pytest.mark.xfail(strict=True)\n" + PY.split("\n", 1)[1], {}),
        ("from missing_package import thing\n" + PY, {}),
        ("# no tests", {}),
        (PY + "def test_second(): pass\n", {}),
        ("import pytest\n@pytest.fixture(autouse=True)\ndef bad(): assert False, 'wrong sum'\n" + PY, {}),
    ],
)
def test_wrong_red(native_ticket, content, change):
    t = native_ticket
    prepare(t, content=content, **change)
    cli(t, "verify", ok=False)
    assert not observe(t)["red"]


@pytest.mark.parametrize(
    "body",
    [
        "test.describe('suite',()=>{test('adds',()=>assert.fail('wrong sum'));test('extra',()=>{})})",
        "test.describe('suite',()=>{test('adds',()=>assert.fail('wrong sum'));test.skip('extra',()=>{})})",
        "test.describe('s',()=>{test.after(()=>{throw Error()});test('adds',()=>assert.fail('wrong sum'))})",
        "test.skip('adds',()=>{})",
        "test('adds',()=>{throw new Error('wrong sum')})",
        "test('other',()=>assert.fail('wrong sum'))",
    ],
)
def test_node_requires_named_assertion(native_ticket, body):
    t = native_ticket
    prepare(t, "node", JS.split("test('adds'")[0] + body)
    cli(t, "verify", ok=False)
    assert not observe(t)["red"]


def configure_python(t, argv):
    with (t.root / ".fixctl.toml").open("a") as config:
        config.write("[verifier]\npython=" + json.dumps(argv) + "\n")
    cli(t, "start", "--offline", "--refresh")


@pytest.mark.parametrize("argv", [["./missing/python"], [sys.executable, "-S"]])
def test_missing_pytest_does_not_prove_red(native_ticket, argv, capsys):
    t = native_ticket
    configure_python(t, argv)
    prepare(t)
    capsys.readouterr()
    cli(t, "verify", ok=False)
    error = json.loads(capsys.readouterr().err)
    assert error["code"] == "PYTEST_UNAVAILABLE" and "verifier.python" in error["next_action"]
    assert not observe(t)["red"]


@pytest.mark.parametrize("flaky_side", [None, "base", "fix"])
def test_pytest_retries_require_consistent_results(native_ticket, monkeypatch, flaky_side):
    t = native_ticket
    configure_python(t, ["env", "RUNNER=project python", sys.executable])
    # Simulate a retry plugin that only publishes the last attempt.
    (t.private / "retry.py").write_text("""
from _pytest.runner import runtestprotocol
def pytest_runtest_protocol(item, nextitem):
    item.retry = False
    runtestprotocol(item, nextitem=nextitem, log=False)
    item.retry = True
    runtestprotocol(item, nextitem=nextitem)
    return True
""")
    monkeypatch.setenv("PYTHONPATH", str(t.private))
    monkeypatch.setenv("PYTEST_PLUGINS", "retry")
    name = prepare(
        t,
        content=f"""
import os
from calc import add
def test_total(request):
    assert os.environ["RUNNER"] == "project python"
    expected = 5
    if os.environ["FIXCTL_SIDE"] == {flaky_side!r} and not request.node.retry:
        expected = -1
    assert add(2, 3) == expected, 'wrong sum'
""",
    )
    cli(t, "verify", ok=flaky_side != "base")
    if flaky_side == "base":
        assert not observe(t)["red"]
        return
    patch(t, name)
    cli(t, "verify", ok=flaky_side != "fix")
    assert observe(t)["green"] == (flaky_side is None)
