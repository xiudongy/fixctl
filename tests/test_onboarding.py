"""First-run inspection, evidence planning and recovery through public interfaces."""

import json
import signal
import subprocess
import sys
import time

import pytest
from workload import cli, fix, fixture, revision

from fixctl.cli import main
from fixctl.decision import observe, submit_review
from fixctl.metrics import report
from fixctl.proof import explain
from fixctl.runtime import handle_hook_event
from fixctl.store import git, read, write

ISOLATED = '[verifier]\nisolated_checks=true\nenvironment_id="v1"\n'


def test_read_only_preflight(tmp_path, capsys):
    git(tmp_path, "init", "-b", "trunk")
    (tmp_path / "pyproject.toml").touch()
    package = tmp_path / "packages" / "front"
    package.mkdir(parents=True)
    (package / "pnpm-lock.yaml").touch()
    write(package / "package.json", dict(scripts={"test": "touch forbidden"}))
    args = ["--repo", str(tmp_path), "init", "--check", "--runtime", "claude"]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["head"] is None and "RUN_INIT" in first["warnings"]
    assert [p["path"] for p in first["packages"]] == [".", "packages/front"]
    assert first["packages"][1]["suggestions"][0]["command"] == "pnpm test"
    assert "forbidden" not in str(first)
    assert not any((tmp_path / f).exists() for f in (".gitignore", ".fixctl.toml", ".claude", ".fixctl"))
    assert main(["--repo", str(tmp_path), "init", "--runtime", "claude"]) == 0
    (tmp_path / ".fixctl.toml").write_text(
        'version=2\n[project]\nworktree_setup_cmd="touch forbidden"\n[[packages]]\npath="packages/front"\ntest_cmd="touch forbidden"\n'
    )
    capsys.readouterr()
    assert main(args) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["setup_configured"] and status["runtime_files"] == ["claude"]
    assert status["packages"][1]["configured"] and "test_execution" in status["unverified"]
    assert not list(tmp_path.rglob("forbidden"))


def event(t, role, agent, tool="", **fields):
    return handle_hook_event(
        dict(
            agent_id=agent,
            agent_type="fixctl-" + role,
            tool_name=tool,
            hook_event_name="PreToolUse" if tool else "SubagentStop",
            cwd=str(t.wt),
            tool_input=fields,
        ),
        t.root,
    )


def verdict(t):
    return dict(
        head=t.head, evidence=observe(t)["evidence"], summary="Verified sums", verdict="approve", findings=[]
    )


def test_sealed_refresh_and_missing_receipt(tmp_path):
    t = fixture(tmp_path, "[governance]\nrequire_seals=true\n")
    cli(t, "verify")
    assert event(t, "fixer", "f", "Edit", file_path="calc.py")[0] == 0
    fix(t)
    cli(t, "verify")
    before = observe(t)
    assert not before["review_ready"] and before["blocker"]["code"] == "MISSING_FIXER_RECEIPT"
    path = t.artifacts / "verdict.json"

    def pre(actor):
        return event(t, "reviewer", actor, "Write", file_path=str(path), content=json.dumps(verdict(t)))

    assert pre("r")[0] == 2
    assert read(t.private / "pending")["actor"] == "host:f"
    assert event(t, "fixer", "f")[0] == 0
    assert observe(t)["review_ready"]
    assert pre("f")[0] == 2
    old = verdict(t)
    submit_review(t, old, "host:r")
    cli(t, "start", "--offline", "--refresh")
    assert not t.load("review")
    cli(t, "verify")
    assert observe(t)["review_ready"] and observe(t)["task"] == "review"
    with pytest.raises(ValueError):
        submit_review(t, old, "host:r")
    assert pre("r")[0] == 0
    path.write_text(json.dumps(verdict(t)))
    assert event(t, "reviewer", "r")[0] == 0
    assert observe(t)["task"] == "publish"
    revision(t)
    cli(t, "start", "--offline", "--refresh")
    assert not (t.private / "fixer").exists()
    cli(t, "verify")
    assert not observe(t)["review_ready"]


def test_policy_change_never_carries_identity(tmp_path):
    t = fixture(tmp_path)
    cli(t, "verify")
    fix(t)
    write(t.private / "fixer", dict(actor="host:a", head=t.head))
    (tmp_path / ".fixctl.toml").write_text("version=2\n[governance]\nrequire_seals=true\n")
    cli(t, "start", "--offline", "--refresh")
    assert not (t.private / "fixer").exists()


def test_plan_follows_execution(tmp_path, capsys):
    t = fixture(tmp_path, ISOLATED)
    (t.artifacts / "repro/tests.sh").write_text('test -f "$FIXCTL_TICKET_DIR/ready"')
    cli(t, "verify")
    fix(t)
    capsys.readouterr()
    cli(t, "verify", ok=False)
    err = json.loads(capsys.readouterr().err)
    assert err["code"] == "TEST_FAILED" and "--failed" in err["next_action"]
    cli(t, "next", "--explain", "--failed", "--role", "main")
    status = json.loads(capsys.readouterr().out)
    assert status["failures"][0]["phase"] == "tests-0"
    planned = status["verification"]["plan"]
    assert [x["reuse"] for x in planned] == [True, True, False]
    assert not status["review_ready"]
    (t.path / "ready").touch()
    cli(t, "verify", "--review")
    perf = report(t, True)
    assert perf["verification_errors"] == {"TEST_FAILED": 1}
    assert all(perf["elapsed_seconds"][k] > 0 for k in ("red", "green", "review", "approved"))
    assert perf["executed_jobs"] == 4 and perf["reused_jobs_on_success"] == 2
    last = [r for r in perf["timeline"] if r["kind"] == "verify"][-1]
    assert last["plan"] == planned and len(last["jobs"]) == 1
    assert last["jobs"][0]["phase_seconds"]["tests-0"] > 0
    cli(t, "next", "--role", "reviewer", "--explain", ok=False)
    # The successful test log is the one referenced by the current proof.
    test = t.load("evidence")["fix"]["tests"][0]
    (t.artifacts / test["run"] / "tests-0.log").write_text("changed")
    assert explain(t, t.head)["plan"][-1]["reason"] == "artifact_invalid"
    revision(t)
    assert explain(t, t.head)["plan"][-1]["reason"] == "commit_changed"
    (t.artifacts / "repro/tests.sh").write_text("changed")
    capsys.readouterr()
    cli(t, "next", ok=False)
    assert json.loads(capsys.readouterr().err)["code"] == "ORACLE_CHANGED"


def test_wait_interrupt_and_resume(tmp_path, capsys):
    t = fixture(tmp_path, 'test_command="true"\n' + ISOLATED)
    (t.artifacts / "repro/tests.sh").write_text("""
touch "$FIXCTL_TICKET_DIR/started"
while ! test -f "$FIXCTL_TICKET_DIR/ready"; do sleep .05; done
""")
    cli(t, "verify")
    fix(t)
    cmd = [sys.executable, "-m", "fixctl", "--repo", str(t.root), "verify", t.id]
    with subprocess.Popen(cmd, stdout=subprocess.DEVNULL) as proc:
        try:
            deadline = time.monotonic() + 15
            while (
                not (t.path / "started").exists()
                or not read(t.path / "evidence.json").get("partial", {}).get("tests", [{}])[0]
            ):
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            capsys.readouterr()
            cli(t, "next")
            view = json.loads(capsys.readouterr().out)
            assert view["task"] == "wait" and view["activity"]["phase"] == "tests-1"
            cli(t, "verify", ok=False)
            assert json.loads(capsys.readouterr().err)["code"] == "TICKET_BUSY"
            proc.send_signal(signal.SIGINT)
            cli(t, "next", "--wait", "10", "--explain")
            state = json.loads(capsys.readouterr().out)
            assert state["task"] == "verify" and not state["green"]
            assert [x["reuse"] for x in state["verification"]["plan"]] == [True, True, True, False]
            assert proc.wait(timeout=5) == 130
        finally:
            if proc.poll() is None:
                (t.path / "ready").touch()
                proc.terminate()
    assert not (t.private / "active").exists()
    assert report(t, False)["verification_errors"] == {"INTERRUPTED": 1}
    (t.path / "ready").touch()
    cli(t, "verify", "--review")
    assert len(list(t.artifacts.glob("*/probe.log"))) == 2
    assert len(list(t.artifacts.glob("*/tests-0.log"))) == 1
    assert len(list(t.artifacts.glob("*/tests-1.log"))) == 2


@pytest.mark.parametrize("setup", ["test -f calc.py", "touch untracked", "exit 2"])
def test_opt_in_setup(tmp_path, capsys, setup):
    t = fixture(tmp_path, f'[project]\nworktree_setup_cmd="{setup}"\n')
    capsys.readouterr()
    cli(t, "init", "--check-setup", ok=setup.startswith("test"))
    if setup.startswith("test"):
        status = json.loads(capsys.readouterr().out)
        assert status["clean_checkout"]["setup"] == "passed"
        assert "test_execution" in status["unverified"]
    assert not (tmp_path / "untracked").exists()
    assert git(tmp_path, "worktree", "list", "--porcelain").count("worktree ") == 2
    assert not t.load("evidence")


def test_review_channel_preflight(tmp_path):
    t = fixture(tmp_path)
    git(t.root, "config", "--local", "--unset", "fixctl.reviewer")
    cli(t, "start", "--offline", "--refresh")
    cli(t, "verify")
    fix(t)
    cli(t, "verify")
    now = observe(t)
    assert not now["review_ready"] and now["blocker"]["code"] == "NO_REVIEWER"
    cli(t, "init", "--runtime", "claude")
    assert observe(t)["review_ready"]
    cli(t, "publish", ok=False)
