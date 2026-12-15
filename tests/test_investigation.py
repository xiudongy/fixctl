"""End-to-end regression cases for partial proof and independent counterexamples."""

import json
from pathlib import Path

import pytest
from test_delivery_evidence import setup_proof
from test_delivery_verifier import prepare, ui_script

from fixctl.cli import main
from fixctl.core.config import load_config
from fixctl.core.engine import compute_next, run_done_gate
from fixctl.core.label import compute_label
from fixctl.core.models import Step
from fixctl.core.scorecard import build_scorecard


def investigate(tmp_path, *, risk=False, options=""):
    repo, store = prepare(tmp_path, options)
    args = ["--repo", str(repo)]
    if risk:
        with store.transaction() as st:
            st.review_reasons = ["migration"]
    base = store.read().base_sha
    cite = dict(file="app/calc.py", line=2, sha=base)
    store.write_json(
        "diagnosis.json",
        dict(
            base_sha=base,
            first_wrong_decision=dict(**cite, why="subtracts"),
            affected_acs=["AC-1"],
            evidence=["2+3 returned -1"],
        ),
    )
    store.write_json(
        "scope.json",
        dict(fix_plan=[dict(**cite, change="add")], hits=[dict(**cite, label="same", action="fix_here")]),
    )
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    return args, store, load_config(repo)


def test_investigation_is_restartable(tmp_path, capsys):
    args, store, cfg = investigate(tmp_path)
    capsys.readouterr()
    assert main([*args, "next", "GH-8", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "investigate"
    assert main([*args, "done", "GH-8", "investigate"]) == 0
    before = store.read()
    assert compute_next(store, cfg).step == Step.FIX
    assert main([*args, "done", "GH-8", "investigate"]) == 0
    assert store.read().gates == before.gates


def test_risky_plan_stays_independent(tmp_path):
    args, store, cfg = investigate(tmp_path, risk=True)
    assert main([*args, "done", "GH-8", "investigate"]) == 0
    assert not store.read().passed_gate(Step.SCOPE)
    assert not store.read().failed_attempts(Step.SCOPE)
    assert compute_next(store, cfg).action == "review_plan"


def test_current_counterexample_preserves_script_result_and_blocks_delivery(tmp_path):
    args, cfg, store = setup_proof(tmp_path, "fast")
    assert main([*args, "verify", "GH-8"]) == 0
    issue = compute_next(store, cfg)
    finding = dict(id="A3", severity="medium", ac="AC-1", title="dense viewport stalls")
    record = dict(
        review_id=issue.review_id,
        kind="combined",
        head=store.read().head_sha,
        verdict="changes_requested",
        findings=[finding],
    )
    store.write_json(Path(issue.result_file).name, record)
    store.write_json("dispositions-1.json", dict(items=[dict(finding="A3", action="defer")]))
    assert not run_done_gate(store, Step.REVIEW, cfg).passed
    row = compute_label(store, store.read()).ac_rows[0]
    assert (row.base_status, row.fix_status, row.met) == ("fail", "pass", False)
    from fixctl.core.summary import proof_summary

    assert "A3" in str(proof_summary(store, ac=None, failed=True))
    assert build_scorecard(store)["ac_met"] == 0
    assert main([*args, "publish", "GH-8"]) == 1
    assert not store.path("published.json").exists()


def test_stale_review_cannot_contest_current_proof(tmp_path):
    args, cfg, store = setup_proof(tmp_path, "fast")
    assert main([*args, "verify", "GH-8"]) == 0
    issue = compute_next(store, cfg)
    store.write_json(
        Path(issue.result_file).name,
        dict(head="old", verdict="changes_requested", findings=[dict(id="A3", severity="medium", ac="AC-1")]),
    )
    assert build_scorecard(store)["ac_met"] == 1


@pytest.mark.parametrize("wrong", ["mode", "role", "action", "outcome", "page", "capture", "side", None])
def test_ui_requires_local_observation(tmp_path, wrong):
    repo, store = prepare(tmp_path)
    args = ["--repo", str(repo)]
    criteria = store.read_json("ac.json")
    criteria["items"][0]["level"] = "ui"
    store.write_json("ac.json", criteria)
    ui = dict(
        mode="live",
        page="/checkout",
        role="member",
        action="submit",
        outcome="rejected",
        capture="result.png",
        side="base",
    )
    if wrong:
        ui[wrong] = {"mode": "mock", "side": "fix", "capture": "missing.png", "page": "/cart?id=1"}.get(
            wrong, ""
        )
    observation = json.dumps(dict(ac="AC-1", status="fail", level="ui", ui=ui))
    store.path("repro/run.sh").write_text(ui_script(observation))
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "lint", "GH-8", "repro"]) == int(bool(wrong))
    if not wrong:
        next(store.path("logs").rglob("result.png")).write_bytes(b"changed")
        assert main([*args, "lint", "GH-8", "repro"]) == 1


def commit_fix(store, *, test=False):
    from fixctl.core.git_ops import run_git

    wt = Path(store.read().worktree)
    (wt / "app/calc.py").write_text("def add(a,b): return a+b\n")
    if test:
        (wt / "tests/test_calc.py").write_text(
            "from app.calc import add\n\ndef test_add(): assert add(3,4)==7\n"
        )
    assert run_git(wt, "commit", "-am", "fix").code == 0


def test_same_input_receipts_survive_resume_but_not_tampering(tmp_path, capsys):
    args, store, _ = investigate(tmp_path, options='environment_id="fixture-v1"')
    assert main([*args, "done", "GH-8", "investigate"]) == 0
    commit_fix(store)
    for command in ("risk", "related", "verify-tests", "done"):
        assert main([*args, command, "GH-8", *(["fix"] if command == "done" else [])]) == 0
    assert main([*args, "verify", "GH-8"]) == 0
    first = store.read_json("verify.json")
    assert first["reused_base"]
    capsys.readouterr()
    assert main([*args, "verify", "GH-8", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["reused_proof"]
    assert first == store.read_json("verify.json")
    store.path(first["base"]["log"]).write_text("modified")
    assert main([*args, "verify", "GH-8"]) == 0
    second = store.read_json("verify.json")
    assert not second["reused_base"] and second["base"] != first["base"]
    assert main([*args, "verify", "GH-8", "--fresh"]) == 0
    assert second["fix"] != store.read_json("verify.json")["fix"]


def test_only_successful_full_mutation_receipts_can_be_shared(tmp_path, capsys):
    args, store, _ = investigate(tmp_path, options='environment_id="fixture-v1"')
    assert main([*args, "done", "GH-8", "investigate"]) == 0
    commit_fix(store, test=True)

    def run(*options):
        capsys.readouterr()
        assert main([*args, "verify-tests", "GH-8", "--json", *options]) == 0
        return json.loads(capsys.readouterr().out)

    first = run()
    assert first["mutation"]["killed"] and not first.get("reused")
    assert run()["reused"]
    assert not run("--no-mutation").get("reused")
    assert not run("--timeout", "45").get("reused")
    assert not run("--fresh").get("reused")
    store.write_json("test-quality.json", {"passed": True})
    assert not run().get("reused")


@pytest.mark.parametrize("change", ["scenario", "persisted", "network", "valid"])
def test_scenario_and_submission_are_frozen(tmp_path, change):
    repo, store = prepare(tmp_path)
    args = ["--repo", str(repo)]
    criteria = store.read_json("ac.json")
    criteria["items"][0].update(level="ui", submission=True, scenario="dense")
    store.write_json("ac.json", criteria)
    ui = dict(
        mode="live",
        page="/checkout",
        role="member",
        action="submit",
        outcome="wrong sum",
        capture="result.png",
        side="base",
        network=change != "network",
        persisted=change != "persisted",
    )
    observation = json.dumps(
        dict(
            ac="AC-1", status="fail", level="ui", ui=ui, scenario="mixed" if change == "scenario" else "dense"
        )
    )
    store.path("repro/run.sh").write_text(ui_script(observation))
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "lint", "GH-8", "repro"]) == int(change != "valid")


def test_incomplete_investigation_does_not_freeze_missing_plan(tmp_path):
    args, store, _ = investigate(tmp_path)
    store.path("scope.json").unlink()
    assert main([*args, "done", "GH-8", "investigate"]) == 1
    assert "ac_freeze" not in store.read().facts
    diagnosis = store.read_json("diagnosis.json")
    diagnosis["premise_check"] = dict(
        elimination_viable=True,
        existing_alternative="reuse existing service",
        option_a_local="patch here",
        option_b_architectural="reuse it",
    )
    store.write_json("diagnosis.json", diagnosis)
    assert main([*args, "done", "GH-8", "investigate"]) == 0
    assert (store.read().stopped or {}).get("reason") == "architecture_choice"
    assert not store.read().passed_gate(Step.SCOPE)


def test_late_evidence_review_rejects_a_green_script(tmp_path):
    args, cfg, store = setup_proof(tmp_path, "expensive")
    review = compute_next(store, cfg)
    head = store.read().head_sha
    store.write_json(
        Path(review.result_file).name,
        dict(head=head, kind="combined", review_id=review.review_id, verdict="approve", findings=[]),
    )
    assert run_done_gate(store, Step.REVIEW, cfg).passed
    assert main([*args, "verify", "GH-8"]) == 0
    issued = compute_next(store, cfg)
    store.write_json(
        Path(issued.result_file).name,
        dict(
            head=head,
            kind="evidence",
            review_id=issued.review_id,
            evidence_digest=issued.brief.split("evidence_digest=")[1][:64],
            verdict="changes_requested",
            findings=[dict(id="F1", ac="AC-1", severity="high", title="bad control")],
        ),
    )
    assert run_done_gate(store, Step.EVIDENCE, cfg).next_action == "rework_fix"
    from fixctl.core.summary import proof_summary

    assert "F1" in str(proof_summary(store, ac=None, failed=True))
    assert build_scorecard(store)["ac_met"] == 0
    assert main([*args, "publish", "GH-8"]) == 1


def test_config_round_trip_preserves_evidence_inputs_and_policy(tmp_path):
    from dataclasses import replace

    from fixctl.core.config import FixctlConfig, PackageConfig, render_config_toml

    cfg = FixctlConfig(repo_root=tmp_path.resolve(), project_name="fixtures")
    cfg = replace(
        cfg,
        packages=(PackageConfig("app", test_globs=("suite/**",), test_cmd="run\ncheck"),),
        governance=replace(cfg.governance, require_seals=True, extra_risk_patterns={"a.b": r"\w+"}),
        models=replace(cfg.models, reviewer="custom"),
        verifier=replace(cfg.verifier, environment_id="v1", health_interval_seconds=1.5),
    )
    (tmp_path / ".fixctl.toml").write_text(render_config_toml(cfg))
    assert load_config(tmp_path) == cfg


def test_usage_accepts_new_phases_and_deduplicates(tmp_path):
    from fixctl.core.performance import import_usage, token_usage
    from fixctl.core.state import TicketStore

    store = TicketStore("GH-8", tmp_path)
    with store.transaction():
        pass
    batch = [
        json.dumps(dict(ticket="GH-8", id=step, step=step, role=role, input=10, cached=6, output=2))
        for step, role in (("investigate", "investigator"), ("proof", "reviewer"))
    ]
    assert import_usage(store, batch * 2) == 2
    assert import_usage(store, batch) == 0
    report = token_usage(store)
    assert report and report["total"] == 24 and report["uncached_plus_output"] == 12


def test_paired_reports_preserve_stops_and_missing_counters():
    from compare_delivery import compare

    def pair(i, after, usage=None):
        old = dict(ticket=str(i), first_published_at="then", engineering_seconds=100, usage=dict(total=100))
        new = dict(ticket=str(i), first_published_at=after, engineering_seconds=50, usage=usage)
        return dict(base=old, candidate=new)

    rows = [pair(1, "now", dict(total=40)), pair(2, "now"), pair(3, None)]
    summary = compare(rows)
    assert summary["ratios"]["total"] == dict(n=1, P50=0.4, P90=None)
    assert summary["ratios"]["engineering_seconds"]["n"] == 2
    assert summary["ratios"]["cached"]["P50"] is None
    assert dict(base="published", candidate="open", count=1) in summary["endpoints"]
    with pytest.raises(ValueError):
        compare(rows * 2)


def test_automatic_risk_uses_actual_diff_without_tiers(tmp_path, capsys):
    from fixctl.core.git_ops import run_git

    args, store, cfg = investigate(tmp_path)
    assert main([*args, "done", "GH-8", "investigate"]) == 0
    wt = Path(store.read().worktree)
    (wt / "app/calc.py").write_text("def add(price, tax): return price + tax\n")
    assert run_git(wt, "commit", "-am", "billing change").code == 0
    for command in ("related", "verify-tests"):
        assert main([*args, command, "GH-8"]) == 0
    assert not store.path("risk.json").exists()
    assert main([*args, "lint", "GH-8", "fix"]) == 0
    assert not store.path("risk.json").exists()
    assert main([*args, "done", "GH-8", "fix"]) == 0
    report = store.read_json("risk.json")
    assert "money_billing" in report["risk_hits"] and "recommended_tier" not in report
    assert main([*args, "verify", "GH-8"]) == 0
    assert {task["kind"] for task in compute_next(store, cfg).parallel_tasks} == {"attack", "tests"}
    capsys.readouterr()
    for command in ("next", "summary", "status", "scorecard"):
        assert main([*args, command, "GH-8", "--json"]) == 0
        out = capsys.readouterr().out
        assert "tier" not in out
        if command != "next":
            assert "money_billing" in out


def test_previous_tickets_keep_permissions_and_conclusion(tmp_path):
    from fixctl.core.gates import required_review_kinds
    from fixctl.core.models import ReviewKind, Verdict
    from fixctl.core.state import TicketState

    (tmp_path / ".fixctl.toml").write_text(
        '[tracker]\nclose_t0_issue="fixed_on_main"\n[forge]\nauto_merge_max_tier="T2"\n'
    )
    cfg = load_config(tmp_path)
    assert cfg.tracker.close_noncode_issue == "fixed_on_main"
    legacy = TicketState.from_dict(dict(ticket="GH-1", tier="T0", conclusion="by_design"))
    assert legacy.conclusion == Verdict.BY_DESIGN
    for tier in ("T2", "T3"):
        state = TicketState.from_dict(dict(ticket="GH-1", tier=tier))
        assert "tier" not in state.to_dict()
        restored = TicketState.from_dict(state.to_dict())
        assert required_review_kinds(cfg, restored) == (ReviewKind.ATTACK, ReviewKind.TESTS)


def test_environment_change_invalidates_live_reports(tmp_path, capsys):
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
    assert compute_label(store, store.read(), cfg).label == "Fixed"
    config = cfg.repo_root / ".fixctl.toml"
    config.write_text(config.read_text().replace("[verifier]", '[verifier]\nenvironment_id="replaced"'))
    capsys.readouterr()
    assert main([*args, "status", "GH-8", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["label"]["label"] != "Fixed"
    assert main([*args, "summary", "GH-8", "--failed"]) == 0
    assert "inputs changed" in capsys.readouterr().out
    assert main([*args, "scorecard", "GH-8", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ac_met"] == 0
    assert main([*args, "publish", "GH-8"]) == 1
