"""Regressions from a browser ticket where the loading indicator probe matched nothing."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from test_delivery_evidence import setup_proof
from test_delivery_verifier import prepare

from fixctl.cli import main
from fixctl.core.acceptance import load_acs, verify_freeze
from fixctl.core.git_ops import is_test_file
from fixctl.core.models import Step, StopReason
from fixctl.core.scorecard import build_scorecard
from fixctl.core.test_parser import parse_test_output


def test_controls_required_on_both_sides_and_archived(tmp_path: Path):
    repo, store = prepare(tmp_path)
    args = ["--repo", str(repo)]
    criteria = store.read_json("ac.json")
    criteria["items"][0]["controls"] = ["forced", "idle"]
    store.write_json("ac.json", criteria)
    run = store.path("repro/run.sh")
    original = run.read_text()
    for value in ("false", '"true"', "true"):
        checks = json.loads('{"forced":' + value + ',"idle":true}')
        run.write_text(original.replace('{"ac":', '{"controls":' + json.dumps(checks) + ',"ac":'))
        assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
        assert main([*args, "lint", "GH-8", "repro"]) == (0 if value == "true" else 1)
    assert main([*args, "done", "GH-8", "repro"]) == 0
    snapshot = store.read().facts["ac_freeze"]
    assert main([*args, "resume", "GH-8", "--redo", "repro"]) == 0
    archived = store.path("oracle-history/1")
    assert (archived / "repro/run.sh").read_text() == run.read_text()
    assert json.loads((archived / "ac.json").read_text()) == criteria
    assert (archived / "verify.json").is_file()
    assert not store.read().passed_gate(Step.REPRO)
    criteria["items"][0].pop("controls")
    store.write_json("ac.json", criteria)
    assert verify_freeze(store, load_acs(store)[0], snapshot)


def test_node_failure_names_and_migration():
    assert not is_test_file("migrations/0038_payment_intents_is_test.sql")
    assert is_test_file("tests/fixtures/a.sql")
    summary = parse_test_output(1, "✖ a failing test (1.23ms)\nℹ tests 2\nℹ pass 1\nℹ fail 1\n")
    assert summary.failed_names() == ["a failing test"]


def test_usage_import_is_scoped_idempotent_and_private(tmp_path: Path, monkeypatch):
    repo, store = prepare(tmp_path)
    event = dict(ticket="GH-8", id="k1", input=100, cached=75, output=10, role="builder", step="fix")
    for _ in range(2):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event) + "\n"))
        assert main(["--repo", str(repo), "usage", "GH-8"]) == 0
    usage = build_scorecard(store)["usage"]
    assert usage["requests"] == 1
    assert usage["uncached_plus_output"] == 35
    assert usage["by_role_uncached_plus_output"] == {"builder": 35}
    assert usage["by_step_uncached_plus_output"] == {"fix": 35}
    assert usage["cache_hit_rate"] == 0.75
    for invalid in (dict(ticket="GH-9"), dict(prompt="private"), dict(cached=120), dict(input=True)):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({**event, **invalid})))
        assert main(["--repo", str(repo), "usage", "GH-8"]) == 1
    assert len(store.path("usage.jsonl").read_text().splitlines()) == 1


def stopped(tmp_path):
    args, _cfg, store = setup_proof(tmp_path, "fast")
    assert main([*args, "verify", "GH-8"]) == 0
    with store.transaction() as state:
        state.stop(StopReason.ARCHITECTURE_CHOICE, "More than 60 cards")
    return args, store


def test_partial_draft_is_separate_and_never_marks_done(tmp_path: Path):
    args, store = stopped(tmp_path)
    before = store.read().to_dict()
    cmd = [*args, "publish", "GH-8", "--draft-only", "--partial"]
    assert main([*cmd, "--dry-run"]) == 0
    assert not store.path("draft.json").exists()
    assert main(cmd) == 0
    assert main(cmd) == 0
    assert store.read().to_dict() == before
    assert not store.path("published.json").exists()
    assert build_scorecard(store)["first_published_at"] is None
    assert build_scorecard(store)["draft"]["head_sha"] == before["head_sha"]
    assert main([*args, "publish", "GH-8"]) == 1
    assert main([*cmd, "--allow-drift"]) == 1
    assert main(cmd[:-1]) == 1


def test_partial_draft_rejects_changed_evidence(tmp_path: Path):
    args, store = stopped(tmp_path)
    store.path(store.read_json("verify.json")["base"]["log"]).write_text("different")
    assert main([*args, "publish", "GH-8", "--draft-only", "--partial"]) == 1
    assert not store.path("draft.json").exists()


def quality_repo(tmp_path: Path):
    from conftest import git

    repo, store = prepare(tmp_path)
    root = Path(store.read().worktree)
    config = repo / ".fixctl.toml"
    config.write_text(
        config.read_text().replace(
            "[governance]",
            """[governance]
slow_test_globs=["tests/browser/*"]
slow_test_timeout_seconds=120
micro_mutation_max=0""",
        )
        + '\nrelated_cmd="runner {files}"\n'
    )
    (root / "tests/browser").mkdir()
    (root / "tests/browser/ui.py").write_text("pass")
    (root / "tests/unit.py").write_text("pass")
    (root / "app/calc.py").write_text("def add(a,b): return a+b\n")
    git(root, "add", "app/calc.py", "tests/browser/ui.py", "tests/unit.py")
    git(root, "commit", "-m", "fix plus browser tests")
    return ["--repo", str(repo)], store


@pytest.mark.parametrize("outcome", ["killed", "survived", "timeout"])
def test_mutation_runs_fast_first_and_timeout_is_not_a_kill(tmp_path, monkeypatch, outcome):
    args, store = quality_repo(tmp_path)
    calls = []

    def runner(cmd, cwd, timeout):
        slow = "browser" in cmd
        calls.append((cwd.name, slow, timeout))
        if cwd.name == "base-wt" and not slow:
            return 1, "assertion"
        if cwd.name == "mut-wt" and not slow:
            return {"timeout": 124, "killed": 1, "survived": 0}[outcome], ""
        return 0, ""

    monkeypatch.setattr("fixctl.core.test_quality._run_cmd", runner)
    assert main([*args, "verify-tests", "GH-8"]) == int(outcome == "timeout")
    assert calls[:4] == [
        ("GH-8", False, 20),
        ("GH-8", True, 125),
        ("base-wt", False, 17),
        ("base-wt", True, 122),
    ]
    mut = store.read_json("test-quality.json")["mutation"]
    assert mut["killed"] == int(outcome == "killed")
    assert [slow for name, slow, _ in calls if name == "mut-wt"] == (
        [False, True] if outcome == "survived" else [False]
    )


def test_overlay_preflight_keeps_original_proof(tmp_path: Path):
    args, _cfg, store = setup_proof(tmp_path, "fast")
    from conftest import git

    wt = Path(store.read().worktree)
    old = store.path("verify.json").read_bytes()
    (wt / "tests/test_overlay.py").write_text("pass")
    git(wt, "add", "tests/test_overlay.py")
    git(wt, "commit", "-m", "add tests")
    assert main([*args, "verify-tests", "GH-8", "--preflight"]) == 0
    assert store.read_json("preflight-base.json")["base"]["ran"]
    assert not store.path("test-quality.json").exists()
    assert store.path("verify.json").read_bytes() == old


@pytest.mark.parametrize("preapproved", [False, True])
def test_capacity_stops_before_implementation(tmp_path, preapproved):
    from fixctl.core.config import load_config
    from fixctl.core.gates import plan_review_required

    repo, store = prepare(tmp_path)
    args = ["--repo", str(repo)]
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "done", "GH-8", "repro"]) == 0
    base = store.read().base_sha
    premise: dict[str, object] = {
        "capacity": {"required": 72, "limit": 60, "measurement": "6 columns x 12 rows"}
    }
    data = dict(
        base_sha=base,
        affected_acs=["AC-1"],
        evidence=["dense case"],
        first_wrong_decision=dict(file="app/calc.py", line=1, sha=base, why="page cap"),
        premise_check=premise,
    )
    store.write_json("diagnosis.json", data)
    assert main([*args, "lint", "GH-8", "diagnose"]) == 1
    premise.update(option_a_local="prefetch", option_b_architectural="change page limit")
    store.write_json("diagnosis.json", data)
    if preapproved:
        assert main([*args, "accept", "GH-8", "architecture", "--reason", "option_a: prefetch"]) == 0
    assert main([*args, "done", "GH-8", "diagnose"]) == 0
    assert plan_review_required(load_config(repo), store.read(), store)
    if preapproved:
        assert store.read().stopped is None
        return
    stop = store.read().stopped or {}
    assert stop["reason"] == "architecture_choice"
    assert "72 exceeds limit 60" in stop["detail"]
    assert main([*args, "resume", "GH-8"]) == 1
    assert store.read().stopped == stop
    assert main([*args, "accept", "GH-8", "architecture", "--reason", "option_a: prefetch"]) == 0
    assert main([*args, "resume", "GH-8"]) == 0
    premise["option_a_local"] = "other approach"
    store.write_json("diagnosis.json", data)
    assert main([*args, "done", "GH-8", "diagnose"]) == 0
    assert store.read().stopped
    assert main([*args, "resume", "GH-8", "--redo", "repro"]) == 0
    assert not store.read().acceptances


def test_fix_controls_and_duplicate_observations(tmp_path):
    from conftest import git

    from fixctl.core.acceptance import parse_ac_jsonl
    from fixctl.core.config import load_config
    from fixctl.core.evidence import proof_error

    repo, store = prepare(tmp_path)
    args = ["--repo", str(repo)]
    criteria = store.read_json("ac.json")
    criteria["items"][0]["controls"] = ["forced", "forced"]
    store.write_json("ac.json", criteria)
    assert load_acs(store)[1]
    criteria["items"][0]["controls"] = ["forced"]
    store.write_json("ac.json", criteria)
    run = store.path("repro/run.sh")
    run.write_text(
        run.read_text()
        .replace('"status":"pass"', '"status":"pass","controls":{"forced":false}')
        .replace('"status":"fail"', '"status":"fail","controls":{"forced":true}')
    )
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "done", "GH-8", "repro"]) == 0
    wt = Path(store.read().worktree)
    (wt / "app/calc.py").write_text("def add(a,b): return a+b\n")
    git(wt, "commit", "-am", "fix")
    from fixctl.core.git_ops import current_head
    from fixctl.core.state import GateRecord, utc_now

    with store.transaction() as state:
        state.head_sha = current_head(wt)
        for step in ("diagnose", "scope", "fix"):
            state.gates.append(GateRecord(step, True, state.head_sha if step == "fix" else None, utc_now()))
    assert main([*args, "verify", "GH-8"]) == 1
    assert "forced" in (proof_error(store, store.read(), load_config(repo)) or "")
    assert not store.read().passed_gate(Step.VERIFY)
    criteria["items"][0].pop("controls")
    store.write_json("ac.json", criteria)
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "lint", "GH-8", "repro"]) == 1
    path = tmp_path / "ac.jsonl"
    path.write_text('{"ac":"AC-1","status":"pass"}\n' * 2)
    assert parse_ac_jsonl(path)["AC-1"]["status"] == "missing"


def test_feedback_keeps_stop_and_refuses_private_or_dirty_draft(tmp_path, capsys):
    args, store = stopped(tmp_path)
    cmd = [*args, "publish", "GH-8", "--draft-only", "--partial", "--dry-run"]
    with store.transaction() as state:
        state.stop(StopReason.PRODUCT_QUESTION, "Fixes #123")
    capsys.readouterr()
    assert main(cmd) == 0
    body = json.loads(capsys.readouterr().out)["body"]
    assert "Fixes #123" not in body and "Review only" in body
    with store.transaction() as state:
        state.stop(StopReason.PRODUCT_QUESTION, "-----BEGIN PRIVATE KEY-----")
    assert main(cmd) == 3
    with store.transaction() as state:
        state.stop(StopReason.PRODUCT_QUESTION, "Decision")
    (Path(store.read().worktree) / "app/calc.py").write_text("pass")
    assert main(cmd) == 1
    assert not store.path("draft.json").exists()


def test_github_partial_draft_verifies_identity(monkeypatch, tmp_path):
    from subprocess import CompletedProcess

    from fixctl.adapters.tracker import GitHubForge
    from fixctl.core.config import FixctlConfig, ForgeConfig
    from fixctl.core.git_ops import CmdResult

    forge = GitHubForge(FixctlConfig(repo_root=tmp_path, forge=ForgeConfig(repo="org/project")))
    remote = "git@github.com:org/project.git"
    monkeypatch.setattr("fixctl.adapters.tracker.run_git", lambda *args: CmdResult(0, remote, ""))
    pr = dict(
        isDraft=True,
        isCrossRepository=False,
        baseRefName="main",
        headRefOid="abc",
        number=8,
        url="url",
        autoMergeRequest=None,
    )
    rows = []
    calls = []

    def gh(cfg, cmd):
        calls.append(cmd[1])
        if cmd[1] == "create":
            assert "--draft" in cmd
            rows.append(pr)
        return CompletedProcess(cmd, 0, json.dumps(rows), "")

    def push(cmd, **kwargs):
        assert cmd[-1] == "abc:refs/heads/feat"
        calls.append("push")
        return CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("fixctl.adapters.tracker._run_gh_cfg", gh)
    monkeypatch.setattr("fixctl.adapters.tracker.resolve_gh_env", lambda cfg: None)
    monkeypatch.setattr("fixctl.adapters.tracker.subprocess.run", push)
    for action in ("create", "edit"):
        calls.clear()
        assert forge.review_draft(tmp_path, "feat", "abc", "main", "title", "body").number == 8
        assert calls == ["list", "push", "list", action, "list"]
    for invalid in (
        dict(isDraft=False),
        dict(autoMergeRequest={}),
        dict(isCrossRepository=True),
        dict(baseRefName="dev"),
    ):
        calls.clear()
        rows[:] = [{**pr, **invalid}]
        with pytest.raises(RuntimeError):
            forge.review_draft(tmp_path, "feat", "abc", "main", "title", "body")
        assert calls == ["list"]
    rows[:] = [pr]
    with pytest.raises(RuntimeError):
        forge._check_draft("feat", "main", "changed")
    remote = "https://github.com/elsewhere/project"
    calls.clear()
    with pytest.raises(RuntimeError, match="origin"):
        forge.review_draft(tmp_path, "feat", "abc", "main", "title", "body")
    assert not calls


def test_unparsed_suites_cannot_establish_a_preexisting_failure():
    from fixctl.core.related import _classify_failures

    new, old = [], []
    _classify_failures("app", 1, {"suite::command"}, 1, {"suite::command"}, new, old)
    assert new and not old
    suite = parse_test_output(1, "✖ a (2ms)\n✖ b (2ms)\nℹ tests 2\nℹ pass 0\nℹ fail 2\n✖ b (2ms)\n")
    _classify_failures("app", 1, set(suite.failed_names()), 1, {"b"}, new, old)
    assert new[-1] == "app:a" and old == ["app:b"]


def test_node_spec_cancellation_and_nested_failure_identity():
    from fixctl.core.test_quality import _unavailable

    timeout = "✖ stalls (10.75ms)\nℹ tests 1\nℹ fail 0\nℹ cancelled 1\n  'test timed out after 10ms'"
    assert _unavailable(1, timeout)
    assert parse_test_output(1, timeout).format == "exit-code"
    report = """▶ sample
  ✖ missing (0.97ms)
✖ sample (1.46ms)
ℹ tests 1
ℹ suites 1
ℹ pass 0
ℹ fail 1
ℹ cancelled 0

✖ failing tests:

test at tests/sample.cjs:1:66
✖ missing (0.97ms)
  AssertionError [ERR_ASSERTION]: 1 == 2
      at TestContext.<anonymous> (/tmp/one/sample.cjs:1:108)
"""
    names = parse_test_output(1, report).failed_names()
    assert len(names) == 1 and names[0].startswith("missing [")
    assert parse_test_output(1, report.replace("/tmp/one", "/tmp/two")).failed_names() == names
    assert parse_test_output(1, report.replace("1 == 2", "2 == 3")).failed_names() != names
    assert parse_test_output(1, report.replace("ℹ cancelled 0", "ℹ cancelled 1")).format == "exit-code"


def test_mutation_preview_and_failed_reverse_apply(tmp_path, monkeypatch, capsys):
    from fixctl.core.git_ops import CmdResult, run_git

    args, store = quality_repo(tmp_path)

    def runner(cmd, cwd, timeout):
        return (1, "expected red") if cwd.name == "base-wt" else (0, "")

    def git(cwd, *command):
        if command[0] == "apply":
            return CmdResult(1, "", "failed")
        return run_git(cwd, *command)

    monkeypatch.setattr("fixctl.core.test_quality._run_cmd", runner)
    monkeypatch.setattr("fixctl.core.test_quality.run_git", git)
    cmd = [*args, "verify-tests", "GH-8"]
    assert main([*cmd, "--no-mutation"]) == 0
    assert "test-quality-preview.json" in capsys.readouterr().out
    assert store.read_json("test-quality-preview.json")["passed"]
    assert not store.path("test-quality.json").exists()
    assert main(cmd) == 1
    report = store.read_json("test-quality.json")
    assert report["mutation"]["skipped"] == 1
    assert report["findings"][0]["code"] == "MUTATION_UNAVAILABLE"


def test_quality_rejects_dirty_head_and_handles_deleted_production_file(tmp_path, monkeypatch):
    from conftest import git

    args, store = quality_repo(tmp_path)
    root = Path(store.read().worktree)
    (root / "tests/unit.py").unlink()
    cmd = [*args, "verify-tests", "GH-8"]
    assert main(cmd) == 1
    assert not store.path("test-quality.json").exists()
    git(root, "restore", "tests/unit.py")
    git(root, "rm", "app/calc.py")
    git(root, "commit", "-m", "remove obsolete module")
    monkeypatch.setattr(
        "fixctl.core.test_quality._run_cmd",
        lambda cmd, cwd, timeout: (int((cwd / "app/calc.py").exists()), ""),
    )
    assert main(cmd) == 0
    assert store.read_json("test-quality.json")["mutation"]["killed"] == 1


def test_reopen_preserves_original_test_overlay_and_approvals(tmp_path):
    repo, store = prepare(tmp_path)
    args = ["--repo", str(repo)]
    wt = Path(store.read().worktree)
    test = wt / "tests/test_probe.py"
    test.write_text("original")
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "done", "GH-8", "repro"]) == 0
    test.write_text("correction")
    with store.transaction() as state:
        state.decisions.append({"ac": "AC-1", "limit": "unproven"})
        state.waivers.append({"gate": "review"})
    assert main([*args, "resume", "GH-8", "--redo", "repro"]) == 0
    assert store.path("oracle-history/1/overlay/tests/test_probe.py").read_text() == "original"
    assert store.read_json("oracle-history/1/state.json")["decisions"]
    assert not store.read().waivers and not store.read().decisions
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "done", "GH-8", "repro"]) == 0
    assert store.path("oracle-history/2/overlay/tests/test_probe.py").read_text() == "correction"


def test_decision_stop_blocks_normal_publish_even_after_all_gates(tmp_path):
    from fixctl.core.engine import compute_next, run_done_gate

    args, cfg, store = setup_proof(tmp_path, "fast")
    assert main([*args, "verify", "GH-8"]) == 0
    review = compute_next(store, cfg)
    store.write_json(
        Path(review.result_file).name,
        dict(
            review_id=review.review_id,
            kind="combined",
            head=store.read().head_sha,
            verdict="approve",
            findings=[],
            evidence_digest=review.brief.split("evidence_digest=")[1][:64],
        ),
    )
    assert run_done_gate(store, Step.REVIEW, cfg).passed
    assert compute_next(store, cfg).step == Step.PUBLISH
    with store.transaction() as state:
        state.stop(StopReason.PRODUCT_QUESTION, "Choose supported densities")
    cmd = [*args, "publish", "GH-8"]
    assert main(cmd) == 1
    assert main([*cmd, "--draft-only", "--partial"]) == 0
    assert main(cmd) == 1
    assert not store.path("published.json").exists()
    assert main([*args, "resume", "GH-8"]) == 0
    assert main(cmd) == 0
    assert not build_scorecard(store)["draft"]["current"]
