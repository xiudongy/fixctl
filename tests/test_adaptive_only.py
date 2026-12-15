"""A new checkout has one workflow and no rollout flags."""

import json
import tomllib
from pathlib import Path

import pytest

from fixctl.cli import main
from fixctl.core.config import FixctlConfig, VerifierConfig, load_config
from fixctl.core.engine import steps_for_state
from fixctl.core.gates import required_review_kinds
from fixctl.core.models import ReviewKind, Step
from fixctl.core.state import TicketState


def test_fresh_project_needs_no_profile_or_cost(python_bug_repo: Path, capsys):
    repo = python_bug_repo
    cmd = ["--repo", str(repo)]
    assert main([*cmd, "init"]) == 0
    config = tomllib.loads((repo / ".fixctl.toml").read_text())
    assert "profile" not in config["governance"]
    assert "cost" not in config["verifier"]
    capsys.readouterr()
    assert main([*cmd, "doctor", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["workflow"] == "adaptive"
    assert report["verification_order"] == "verify_first"
    assert "governance_profile" not in report
    state = TicketState("GH-8")
    cfg = load_config(repo)
    assert steps_for_state(state, cfg)[-4:] == (Step.VERIFY, Step.REVIEW, Step.EVIDENCE, Step.PUBLISH)
    assert required_review_kinds(cfg, state) == (ReviewKind.COMBINED,)
    state.review_reasons = ["authorization rules changed"]
    assert required_review_kinds(cfg, state) == (ReviewKind.ATTACK, ReviewKind.TESTS)


@pytest.mark.parametrize(
    "setting",
    [
        'profile = "lean"',
        'profile = "standard"',
        'profile = "strict"',
        'profile = "adaptive"',
        "builder_mode = false",
        "agent_seals = false",
        "combine_diagnose_scope = false",
        "risk_gated_plan_review = false",
        'verify_before_review = "off"',
        "require_verify_tests_before_review = false",
    ],
)
def test_removed_switches_cannot_silently_set_policy(tmp_path: Path, setting: str):
    (tmp_path / ".fixctl.toml").write_text("[governance]\n" + setting)
    with pytest.raises(ValueError, match="governance"):
        load_config(tmp_path)


@pytest.mark.parametrize(
    ("verifier", "first"),
    [
        (VerifierConfig(), Step.VERIFY),
        (VerifierConfig(browser="playwright"), Step.REVIEW),
        (VerifierConfig(mode="ephemeral"), Step.REVIEW),
        (VerifierConfig(mode="ephemeral", cost="fast"), Step.VERIFY),
        (VerifierConfig(cost="expensive"), Step.REVIEW),
    ],
)
def test_cost_only_changes_order(tmp_path: Path, verifier: VerifierConfig, first: Step):
    cfg = FixctlConfig(repo_root=tmp_path, verifier=verifier)
    steps = steps_for_state(TicketState("GH-1"), cfg)
    assert steps[-4] == first
    assert set(steps[-4:]) == {Step.REVIEW, Step.VERIFY, Step.EVIDENCE, Step.PUBLISH}


@pytest.mark.parametrize("code", ["HYGIENE_FAILED", "DEADLOCK_ON_BASE", "GLOBAL_LEAK", "UNKNOWN"])
def test_failed_checks_block_even_with_medium_severity(code):
    from fixctl.core.test_quality import quality_blocked

    assert quality_blocked(
        {"passed": False, "head": {"passed": True}, "findings": [{"code": code, "severity": "medium"}]}
    )
