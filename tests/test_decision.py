"""Local decisions are repeatable, observable and rechecked before outbound work."""

import json
from itertools import combinations
from pathlib import Path

import pytest
from test_investigation import commit_fix, investigate

from fixctl.cli import main
from fixctl.core.decision import Snapshot, decide, steps_for_state
from fixctl.core.engine import compute_next
from fixctl.core.git_ops import run_git
from fixctl.core.models import Step
from fixctl.core.state import TicketState
from tests.conftest import approve_verified_change


def test_no_subset_of_the_required_receipts_can_authorize_publish():
    steps = steps_for_state(TicketState("GH-1"))
    for count in range(len(steps)):
        for have in combinations(steps[:-1], count):
            facts = Snapshot(steps, frozenset(have))
            result = decide(facts)
            assert decide(facts) == result
            assert result.next_step == next(s for s in steps if s not in have)
            assert result.summary()["ready_to_publish"] == (have == steps[:-1])
            assert result.missing(Step.PUBLISH) == [s.value for s in steps[:-1] if s not in have]
    ready = frozenset(steps[:-1])
    for reason in ("architecture_choice", "blocked", "stale_base"):
        stopped = decide(Snapshot(steps, ready, stop=reason))
        assert stopped.next_step is None and stopped.blocker == reason


def ready_ticket(tmp_path):
    args, store, cfg = investigate(tmp_path)
    assert main([*args, "done", "GH-8", "investigate"]) == 0
    commit_fix(store)
    for command in ("related", "verify-tests"):
        assert main([*args, command, "GH-8"]) == 0
    assert main([*args, "done", "GH-8", "fix"]) == 0
    approve_verified_change(cfg.repo_root, store)
    return args, store, cfg


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("review", Step.REVIEW),
        ("log", Step.VERIFY),
        ("related", Step.FIX),
        ("diagnosis", Step.DIAGNOSE),
        ("head", Step.FIX),
    ],
)
def test_read_only_decision_agrees_with_dispatch_and_blocks_publish(tmp_path, capsys, change, expected):
    args, store, cfg = ready_ticket(tmp_path)
    state = store.read()
    if change == "review":
        store.path(state.reviews[-1].file).unlink()
    elif change == "log":
        store.path(store.read_json("verify.json")["fix"]["log"]).write_text("changed")
    elif change == "related":
        store.write_json("related.json", {"head_sha": state.head_sha, "passed": False})
    elif change == "diagnosis":
        store.write_json("diagnosis-wrong.json", {"reason": "new observation"})
    else:
        assert run_git(Path(state.worktree), "commit", "--allow-empty", "-m", "new head").code == 0

    before = store.state_path.read_bytes()

    def read(command):
        capsys.readouterr()
        assert main([*args, command, store.ticket, "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    status, summary = read("status"), read("summary")
    for key in ("passed_steps", "next_step", "blocker", "ready_to_publish"):
        assert status[key] == summary[key]
    assert not status["ready_to_publish"] and status["next_step"] == expected
    assert expected not in status["passed_steps"]
    assert status["label"]["label"] == summary["verdict"] != "Fixed"
    assert main([*args, "lint", store.ticket, "publish"]) == 1
    assert main([*args, "publish", store.ticket]) == 1
    assert not store.path("published.json").exists()
    assert store.state_path.read_bytes() == before
    assert compute_next(store, cfg).step == expected


def test_change_during_render_blocks_publish(tmp_path, monkeypatch):
    import fixctl.cli as cli

    args, store, _ = ready_ticket(tmp_path)
    original = cli.render_ticket_outputs

    def render(*args, **kwargs):
        result = original(*args, **kwargs)
        store.path("verify.json").unlink()
        return result

    monkeypatch.setattr(cli, "render_ticket_outputs", render)
    monkeypatch.setattr(cli, "get_forge", lambda *_: pytest.fail("forge called with stale evidence"))
    assert main([*args, "publish", store.ticket]) == 1
    assert not store.path("published.json").exists()


def test_plan_approval_is_bound_to_the_reviewed_scope(tmp_path):
    args, store, cfg = investigate(tmp_path, risk=True)
    assert main([*args, "done", store.ticket, "investigate"]) == 0
    plan = compute_next(store, cfg)
    assert plan.action == "review_plan"
    store.write_json(Path(plan.result_file).name, dict(verdict="approve", findings=[]))
    scope = store.read_json("scope.json")
    scope["fix_plan"][0]["change"] = "different implementation"
    store.write_json("scope.json", scope)
    assert main([*args, "done", store.ticket, "scope"]) == 1
    replacement = compute_next(store, cfg)
    assert replacement.action == "review_plan" and replacement.review_id != plan.review_id
    store.write_json(Path(replacement.result_file).name, dict(verdict="approve", findings=[]))
    assert main([*args, "done", store.ticket, "scope"]) == 0
