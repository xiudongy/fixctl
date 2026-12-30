"""Regressions for isolated verification and evidence-request recovery."""

import json
import os
import signal
import subprocess
import sys
import time

import pytest
from workload import cli, fix, fixture, revision

from fixctl.decision import observe, submit_review
from fixctl.store import digest, git, read, write

ISOLATED = '[verifier]\nisolated_checks=true\nenvironment_id="calc-v1"\n'


def test_script_disappears_between_dispatch_and_setup(tmp_path):
    # With one worker the first command hides the script until the next setup runs.
    t = fixture(
        tmp_path,
        """
test_command = 'mv "$FIXCTL_REPRO/tests.sh" "$FIXCTL_TICKET_DIR/held"'
[project]
worktree_setup_cmd = 'if test -f "$FIXCTL_TICKET_DIR/held"; then mv "$FIXCTL_TICKET_DIR/held" "$FIXCTL_REPRO/tests.sh"; fi'
"""
        + ISOLATED,
    )
    script = t.artifacts / "repro/tests.sh"
    script.write_text('echo mandatory; test -f "$FIXCTL_TICKET_DIR/ready"\n')
    cli(t, "verify")
    fix(t)
    cli(t, "verify", "--review", ok=False)
    assert script.is_file()
    assert next(t.artifacts.glob("*/tests-1.log")).read_text() == "mandatory\n"
    assert observe(t)["task"] == "verify"
    cli(t, "publish", ok=False)
    (t.path / "ready").touch()
    cli(t, "verify", "--review")
    assert observe(t)["task"] == "publish"


def test_legacy_receipt_without_test_log_has_no_credit(tmp_path):
    t = fixture(tmp_path, ISOLATED)
    cli(t, "verify")
    fix(t)
    cli(t, "verify")
    # Model a pre-fix receipt that was pinned with only setup.log.
    proof = t.load("evidence")
    proof["fix"].pop("test_count", None)
    test = proof["fix"]["tests"][0]
    folder = t.artifacts / test["run"]
    (folder / "tests-0.log").unlink()
    (folder / "setup.log").write_text("setup")
    test["digest"] = digest(folder)
    t.pin("evidence", proof)
    assert observe(t)["task"] == "verify"
    cli(t, "verify", "--review")
    fresh = t.load("evidence")["fix"]["tests"][0]
    assert fresh["run"] != test["run"]
    assert (t.artifacts / fresh["run"] / "tests-0.log").is_file()


@pytest.mark.parametrize("changed", [False, True])
def test_request_follows_same_head_across_refresh(tmp_path, changed):
    t = fixture(tmp_path)
    cli(t, "verify")
    fix(t)
    cli(t, "verify")
    before = observe(t)
    request = dict(head=t.head, evidence=before["evidence"], request="needs_evidence", summary="Check 3+2")
    submit_review(t, request, "host:r")
    if changed:
        revision(t)
    cli(t, "start", "--offline", "--refresh")
    assert read(next(t.artifacts.glob("previous-*/review.json")))["summary"] == "Check 3+2"
    cli(t, "verify", "--review", ok=changed)
    if not changed:
        now = observe(t)
        assert now["needs_evidence"] == "Check 3+2"
        assert before["evidence"] != now["evidence"]
        cli(t, "publish", ok=False)
        path = tmp_path / "answer.json"
        write(path, dict(head=t.head, evidence=now["evidence"], observation="3+2 returned 5"))
        cli(t, "verify", "--supplement", str(path), "--review")
    assert observe(t)["task"] == "publish"


def test_malformed_control_stops_queued_test(tmp_path):
    t = fixture(tmp_path, ISOLATED)
    repro = t.artifacts / "repro"
    acs = read(repro / "ac.json")
    acs["items"][1]["controls"] = ["zero"]
    write(repro / "ac.json", acs)
    probe = repro / "run.sh"
    probe.write_text(
        probe.read_text().replace(
            """echo '{"ac":"AC-2","status":"pass"}'""",
            """controls='{"zero":true}'
if test "$FIXCTL_SIDE" = fix && ! test -f "$FIXCTL_TICKET_DIR/ready"; then controls=null; fi
printf '{"ac":"AC-2","status":"pass","controls":%s}\\n' "$controls" """,
        )
    )
    cli(t, "verify")
    fix(t)
    cli(t, "verify", ok=False)
    assert not list(t.artifacts.glob("*/tests-0.log"))
    assert observe(t)["task"] == "verify"
    (t.path / "ready").touch()
    cli(t, "verify", "--review")
    assert len(list(t.artifacts.glob("*/tests-0.log"))) == 1


@pytest.mark.parametrize("workers", [1, 2])
def test_interrupt_stops_checks_and_releases_ticket(tmp_path, workers):
    t = fixture(
        tmp_path,
        """test_command = 'bash "$FIXCTL_REPRO/wait.sh" test'
"""
        + ISOLATED
        + f"workers={workers}\n",
    )
    repro = t.artifacts / "repro"
    (repro / "wait.sh").write_text("""
cd "$FIXCTL_TICKET_DIR"
(sleep 3; touch "$1-descendant") &
echo "$!" > "$1-started"
wait
""")
    probe = repro / "run.sh"
    probe.write_text(probe.read_text() + '\nbash "$FIXCTL_REPRO/wait.sh" probe\n')
    (repro / "tests.sh").write_text('touch "$FIXCTL_TICKET_DIR/queued"\n')
    cli(t, "verify")
    fix(t)
    with subprocess.Popen([sys.executable, "-m", "fixctl", "--repo", str(t.root), "verify", t.id]) as proc:
        deadline = time.monotonic() + 15
        signals = [t.path / "probe-started", t.path / "test-started"][:workers]
        while not all(p.exists() for p in signals):
            assert proc.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        proc.send_signal(signal.SIGINT)
        assert proc.wait(timeout=2) == 130
    assert not (t.path / "queued").exists()
    if workers == 1:
        assert not (t.path / "test-started").exists()
    for marker in signals:
        pid = int(marker.read_text())
        deadline = time.monotonic() + 1
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            assert time.monotonic() < deadline, f"Child {pid} survived cancellation"
            time.sleep(0.02)
    assert not list(t.path.glob("*-descendant"))
    assert git(t.root, "worktree", "list", "--porcelain").count("worktree ") == 2
    with t.locked():
        assert observe(t)["task"] == "verify"


def test_failed_test_cancels_running_probe_and_queued_check(tmp_path, capsys):
    t = fixture(
        tmp_path,
        """test_command = 'cd "$FIXCTL_TICKET_DIR"; while ! test -f started; do sleep .05; done; exit 1'
"""
        + ISOLATED
        + "workers=2\ntimeout_seconds=5\n",
    )
    repro = t.artifacts / "repro"
    with (repro / "run.sh").open("a") as probe:
        probe.write('cd "$FIXCTL_TICKET_DIR"; touch started; sleep 2; touch finished\n')
    cli(t, "verify")
    fix(t)
    capsys.readouterr()
    cli(t, "verify", ok=False)
    assert json.loads(capsys.readouterr().err)["code"] == "TEST_FAILED"
    assert (t.path / "started").exists() and not (t.path / "finished").exists()
    assert not list(t.artifacts.glob("*/tests-1.log"))
    assert not t.load("evidence").get("partial", {}).get("run")
    cli(t, "next", "--failed")
    (failure,) = json.loads(capsys.readouterr().out)["failures"]
    assert failure["phase"] == "tests-0"
