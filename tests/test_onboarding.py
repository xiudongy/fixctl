"""First-run inspection, evidence planning and recovery through public interfaces."""

import json
import signal
import subprocess
import sys
import time

import pytest
from workload import cli, fix, fixture, report, revision

from fixctl import store
from fixctl.cli import main
from fixctl.decision import observe, submit_review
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
    args = ["--repo", str(tmp_path), "doctor", "--runtime", "claude"]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["head"] is None and "RUN_SETUP" in first["warnings"]
    assert first["packages"] == []
    assert "SUPPLY_TEST_COMMAND_OR_TESTS_SH" in first["warnings"]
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
    assert status["packages"] == [dict(path="packages/front", valid=True)]
    assert "test_execution" in status["unverified"]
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
    last = [r for r in perf["timeline"] if r["kind"] == "verify"][-1]
    assert last["ok"] and not last["jobs"] and "plan" not in last
    assert len(list(t.artifacts.glob("*/probe.log"))) == 2
    cli(t, "next", "--role", "reviewer", "--explain", ok=False)
    # The successful test log is the one referenced by the current proof.
    test = t.load("evidence")["fix"]["tests"][0]
    (t.artifacts / test["run"] / "tests-0.log").write_text("changed")
    assert observe(t, explain=True)["verification"]["plan"][-1]["reason"] == "artifact_invalid"
    revision(t)
    assert observe(t, explain=True)["verification"]["plan"][-1]["reason"] == "commit_changed"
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
    cli(t, "doctor", "--run-setup", ok=setup.startswith("test"))
    if setup.startswith("test"):
        status = json.loads(capsys.readouterr().out)
        assert status["clean_checkout"]["setup"] == "passed"
        assert "test_execution" in status["unverified"]
    assert not (tmp_path / "untracked").exists()
    assert git(tmp_path, "worktree", "list", "--porcelain").count("worktree ") == 2
    assert not t.load("evidence")


def test_review_channel_preflight(tmp_path, capsys):
    t = fixture(tmp_path)
    git(t.root, "config", "--local", "--unset", "fixctl.reviewer")
    cli(t, "start", "--offline", "--refresh")
    cli(t, "verify")
    fix(t)
    cli(t, "verify")
    capsys.readouterr()
    cli(t, "next", "--role", "main")
    now = json.loads(capsys.readouterr().out)
    assert now["review_ready"] and now["review_channel"] == "named_host"
    assert now["warnings"] == ["HOST_CAPABILITY_UNVERIFIED"]
    cli(t, "publish", ok=False)
    cli(t, "setup", "--runtime", "claude")
    assert observe(t)["review_ready"] and not observe(t).get("warnings")
    for rel in ("agents/fixctl-reviewer.md", "skills/fixctl/roles/reviewer.md"):
        (tmp_path / ".claude" / rel).unlink()
        now = observe(t)
        assert not now["review_ready"] and now["blocker"]["code"] == "NO_REVIEWER"
        assert "fixctl update" in now["next_action"]
        cli(t, "update")
        assert observe(t)["review_ready"]
    cli(t, "publish", ok=False)


@pytest.mark.parametrize("bad_input", ["run.sh", "ac.json", "mixed", "invalid_ac", "native", "tests.sh"])
def test_plan_and_verifier_agree_on_invalid_inputs(tmp_path, capsys, bad_input):
    t = fixture(tmp_path)
    repro = t.artifacts / "repro"
    if bad_input == "invalid_ac":
        write(repro / "ac.json", {"items": []})
    elif bad_input in ("mixed", "native"):
        if bad_input == "native":
            (repro / "run.sh").unlink()
            (repro / "ac.json").unlink()
        write(repro / "native.json", {})
    else:
        (repro / bad_input).unlink()
    capsys.readouterr()
    cli(t, "next", "--explain")
    planned = json.loads(capsys.readouterr().out)["verification"]
    assert "plan" not in planned
    cli(t, "verify", ok=False)
    error = json.loads(capsys.readouterr().err)
    assert error == planned["blocker"]
    cli(t, "next", "--failed")
    assert json.loads(capsys.readouterr().out)["failures"] == [dict(phase="inputs", error=error["code"])]
    assert not t.load("evidence")


def test_offline_report_after_failed_fix_and_dirty_checkout(tmp_path):
    t = fixture(tmp_path)
    fix(t)
    (t.artifacts / "repro/tests.sh").write_text("exit 3")
    cli(t, "verify", ok=False)
    assert observe(t)["red"]
    (t.wt / "calc.py").write_text("uncommitted")
    summary = report(t)
    assert "red" in summary["milestones"] and "green" not in summary["milestones"]
    assert summary["verification_errors"] == {"TEST_FAILED": 1}


def test_explain_hashes_once_per_view_and_rechecks_after_changes(tmp_path, monkeypatch):
    t = fixture(tmp_path)
    cli(t, "verify")
    fix(t)
    cli(t, "verify")
    reads = []
    original = store.sha

    def counted(path):
        if path.name == "probe.log":
            reads.append(path)
        return original(path)

    monkeypatch.setattr(store, "sha", counted)
    assert observe(t, explain=True)["green"]
    assert len(reads) == len(set(reads)) == 2
    reads[0].write_text("log changed")
    assert not observe(t, explain=True)["green"]
