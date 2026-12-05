"""Regression tests proving every Critical/High/Medium finding from independent prod review is permanently closed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fixctl.adapters.runtime import setup_runtime
from fixctl.adapters.tracker import GitHubCommentChannel, _gh_issue_number
from fixctl.cli import main
from fixctl.core.config import FixctlConfig, GovernanceConfig, TrackerConfig, find_repo_root, load_config
from fixctl.core.git_ops import current_head, is_production_file
from fixctl.core.hook import check_shell_command, handle_hook_event
from fixctl.core.models import GovernanceProfile
from fixctl.core.privacy import load_local_secrets, scan_privacy
from fixctl.core.seals import seals_enforced
from fixctl.core.state import ReviewIssue, TicketStore, utc_now
from tests.conftest import git


def test_out_of_order_publish_and_done_publish_are_refused(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-301", "--offline", "--title", "Skip attempt"]) == 0
    assert main(["--repo", str(repo), "done", "GH-301", "intake"]) == 0

    # Attempting to publish or done publish before repro/diagnose/scope/fix/review/verify MUST fail!
    assert main(["--repo", str(repo), "publish", "GH-301"]) == 1
    assert main(["--repo", str(repo), "done", "GH-301", "publish"]) == 1


@pytest.mark.parametrize(
    "cmd",
    [
        "fixctl --repo . waive GH-1 review --reason bypass",
        "fixctl --repo=/tmp/r accept GH-1 NV-1111 --reason bypass",
        "fixctl hook",
        "python3 -m fixctl waive GH-1 review --reason bypass",
        "uv run fixctl waive GH-1 review --reason bypass",
        "FIXCTL_AGENT_SEALS=0 fixctl done GH-1 fix",
        "export FIXCTL_AGENT_SEALS=0",
        "bash -c 'git push --force origin fix/gh-1'",
        "bash <<'EOF'\ngit push --force origin fix/gh-1\nEOF",
        "cp /tmp/fake.json .fixctl/tickets/GH-1/state.json",
        "cat > .fixctl/tickets/GH-1/review-R1-attack.json",
        "git push origin +fix/gh-1",
        "git push origin :fix/gh-1",
        "git push origin HEAD:refs/heads/main",
        "git commit -n -m 'bypass hook'",
        "git -c core.hooksPath=/dev/null commit -m 'bypass'",
        "git add ./",
        "gh api -X PUT repos/org/repo/pulls/42/merge",
    ],
)
def test_hardened_pretooluse_blocks_all_adversarial_bypasses(cmd: str) -> None:
    assert check_shell_command(cmd) is not None, f"Expected PreToolUse to block: {cmd}"


def test_null_agent_type_cannot_edit_review_file(tmp_path: Path) -> None:
    code, _ = handle_hook_event(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "replace_file_content",
            "agent_type": None,
            "tool_input": {"TargetFile": str(tmp_path / ".fixctl/tickets/GH-1/review-R1-attack.json")},
        },
        repo_root=tmp_path,
    )
    assert code == 2


def test_strict_profile_cannot_disable_seals_via_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIXCTL_AGENT_SEALS", "0")
    cfg = FixctlConfig(
        repo_root=tmp_path, governance=GovernanceConfig(profile=GovernanceProfile.STRICT, agent_seals=True)
    )
    assert seals_enforced(cfg) is True


def test_file_reply_spoofing_blocked_for_github_provider(tmp_path: Path) -> None:
    fake = tmp_path / "fake.json"
    fake.write_text(
        json.dumps({"author": "alice", "body": "/fixctl accept NV-1234: spoofed"}), encoding="utf-8"
    )
    cfg = FixctlConfig(repo_root=tmp_path, tracker=TrackerConfig(provider="github", repo="org/repo"))
    ch = GitHubCommentChannel(cfg)
    with pytest.raises(PermissionError):
        ch.fetch_comment(f"file://{fake}")


def test_comment_parser_requires_prefix_and_ignores_quotes_and_fences(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    ch = GitHubCommentChannel(cfg)
    body = (
        "Accept this PR when ready:\n"
        "> /fixctl accept NV-1111: quoted instruction should be ignored\n"
        "```text\n"
        "/fixctl accept NV-2222: fenced example should be ignored\n"
        "```\n"
        "/fixctl accept NV-3333: real human acceptance\n"
    )
    cmds = ch.parse_commands(body)
    assert len(cmds) == 1
    assert cmds[0].target == "NV-3333"


def test_production_file_classification_no_false_positives() -> None:
    assert is_production_file("src/latest.py") is True
    assert is_production_file("src/attestation/auth.py") is True
    assert is_production_file("src/inspector/billing.ts") is True
    assert is_production_file("src/openapi_spec.yaml") is True
    assert is_production_file("migrations/001_add_latest.sql") is True
    assert is_production_file(".github/workflows/ci.yml") is False
    assert is_production_file(".gitignore") is False
    assert is_production_file("tests/test_calc.py") is False
    assert is_production_file("src/calc.test.ts") is False


def test_find_repo_root_from_inside_linked_worktree(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-302", "--offline", "--title", "Worktree root"]) == 0
    cfg = load_config(repo)
    wt = Path(TicketStore("GH-302", cfg.tickets_root).read().worktree)
    assert find_repo_root(wt) == repo.resolve()
    assert find_repo_root(wt / "src") == repo.resolve()


def test_freeze_catches_guard_deletion_helper_mutation_and_unproven_without_human(
    python_bug_repo: Path,
) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-303", "--offline", "--title", "Freeze guards"]) == 0
    assert main(["--repo", str(repo), "done", "GH-303", "intake"]) == 0

    cfg = load_config(repo)
    store = TicketStore("GH-303", cfg.tickets_root)
    base_sha = store.read().base_sha

    # Unproven defect AC without human decision MUST fail repro gate
    store.write_json(
        "ac.json",
        {"items": [{"id": "AC-1", "kind": "defect", "description": "Unproven", "unproven": "hard"}]},
    )
    assert main(["--repo", str(repo), "done", "GH-303", "repro"]) == 1

    # Now define defect + guard + helper script under repro/
    store.write_json(
        "ac.json",
        {
            "items": [
                {"id": "AC-1", "kind": "defect", "description": "Fails on base", "level": "unit"},
                {"id": "AC-2", "kind": "guard", "description": "Passes on base", "level": "unit"},
            ]
        },
    )
    helper = store.path("repro/helper.sh")
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text("echo ok\n", encoding="utf-8")
    store.path("repro/run.sh").write_text(
        "#!/usr/bin/env bash\n"
        'echo \'{"ac":"AC-1","status":"fail","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        'echo \'{"ac":"AC-2","status":"pass","level":"unit"}\' >> "$FIXCTL_AC_LOG"\n'
        "exit 1\n",
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "verify", "GH-303", "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", "GH-303", "repro"]) == 0
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["repro"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-303", "diagnose"]) == 0

    # Deleting guard AC-2 after freeze MUST fail scope gate!
    store.write_json(
        "ac.json",
        {"items": [{"id": "AC-1", "kind": "defect", "description": "Fails on base", "level": "unit"}]},
    )
    store.write_json(
        "scope.json", {"fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha}], "hits": []}
    )
    assert main(["--repo", str(repo), "done", "GH-303", "scope"]) == 1

    # Restore ac.json, now mutate repro/helper.sh -> MUST still fail scope gate!
    store.write_json(
        "ac.json",
        {
            "items": [
                {"id": "AC-1", "kind": "defect", "description": "Fails on base", "level": "unit"},
                {"id": "AC-2", "kind": "guard", "description": "Passes on base", "level": "unit"},
            ]
        },
    )
    helper.write_text("echo tampered\n", encoding="utf-8")
    assert main(["--repo", str(repo), "done", "GH-303", "scope"]) == 1


def test_setup_claude_installs_agents_and_refuses_corrupt_settings(tmp_path: Path) -> None:
    res = setup_runtime("claude", tmp_path, scope="project")
    assert len(res["agents"]) == 6
    assert (tmp_path / ".claude" / "agents" / "fixctl-reviewer.md").is_file()
    assert (tmp_path / ".claude" / "agents" / "fixctl-fixer.md").is_file()

    # Corrupt settings.json must raise ValueError instead of silently wiping user config
    (tmp_path / ".claude" / "settings.json").write_text("{ invalid json", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSON"):
        setup_runtime("claude", tmp_path, scope="project")


def test_gh_issue_number_with_comment_anchor_and_privacy_env_comments(tmp_path: Path) -> None:
    assert _gh_issue_number("https://github.com/org/repo/issues/418#issuecomment-999999") == "418"

    (tmp_path / ".env").write_text("API_SECRET=my_real_secret_val # prod comment\n", encoding="utf-8")
    terms = load_local_secrets(tmp_path, (".env",))
    assert "local_env_secret" in scan_privacy("leaked my_real_secret_val", terms)
    assert "url_credentials" in scan_privacy("postgres://admin:supersecret123@db.internal:5432/app", terms)


def test_ephemeral_teardown_runs_even_when_up_fails(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    down_marker = repo / ".down-ran"
    cfg_path = repo / ".fixctl.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8").replace(
            'mode = "worktree"',
            f'mode = "ephemeral"\nup = "exit 1"\ndown = "touch {down_marker}"',
        ),
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "intake", "GH-304", "--offline", "--title", "Up fails"]) == 0
    assert main(["--repo", str(repo), "verify", "GH-304", "--side", "base"]) == 0
    assert down_marker.is_file()


def test_review_cross_reviewer_finding_collision_and_rework_reopens_fix(
    python_bug_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIXCTL_AGENT_SEALS", "0")
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-305", "--offline", "--title", "Collision"]) == 0
    assert main(["--repo", str(repo), "done", "GH-305", "intake"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-305", cfg.tickets_root)
    wt = Path(store.read().worktree)
    base_sha = store.read().base_sha

    store.write_json(
        "ac.json", {"items": [{"id": "AC-1", "kind": "defect", "description": "bug", "level": "unit"}]}
    )
    store.path("repro").mkdir(parents=True, exist_ok=True)
    store.path("repro/run.sh").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    assert main(["--repo", str(repo), "verify", "GH-305", "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", "GH-305", "repro"]) == 0
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["e"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-305", "diagnose"]) == 0
    store.write_json(
        "scope.json", {"fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha}], "hits": []}
    )
    assert main(["--repo", str(repo), "next", "GH-305"]) == 0
    store.write_json(
        "review-P1-plan.json",
        {"review_id": "P1-plan", "kind": "plan", "head": None, "verdict": "approve", "findings": []},
    )
    assert main(["--repo", str(repo), "done", "GH-305", "scope"]) == 0

    (wt / "src" / "calc.py").write_text(
        "# patch\n" + (wt / "src" / "calc.py").read_text(encoding="utf-8"), encoding="utf-8"
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "fix(GH-305): patch")
    head = current_head(wt)
    assert main(["--repo", str(repo), "risk", "GH-305"]) == 0
    store.write_json(
        "related.json",
        {
            "base_sha": base_sha,
            "head_sha": head,
            "passed": True,
            "new_failures": [],
            "preexisting_failures": [],
            "not_verified": [],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-305", "fix"]) == 0

    with store.transaction() as st:
        st.reviews.append(
            ReviewIssue(
                id="R1-attack",
                kind="attack",
                round=1,
                head=head,
                file="review-R1-attack.json",
                issued_at=utc_now(),
            )
        )
        st.reviews.append(
            ReviewIssue(
                id="R1-tests",
                kind="tests",
                round=1,
                head=head,
                file="review-R1-tests.json",
                issued_at=utc_now(),
            )
        )
    # Both reviewers emit finding ID "F-1": attack is critical, tests is low!
    store.write_json(
        "review-R1-attack.json",
        {
            "review_id": "R1-attack",
            "kind": "attack",
            "head": head,
            "verdict": "changes_requested",
            "findings": [{"id": "F-1", "severity": "critical", "summary": "SQLi"}],
        },
    )
    store.write_json(
        "review-R1-tests.json",
        {
            "review_id": "R1-tests",
            "kind": "tests",
            "head": head,
            "verdict": "changes_requested",
            "findings": [{"id": "F-1", "severity": "low", "summary": "naming"}],
        },
    )
    # Plain "F-1" defer MUST be rejected because of cross-reviewer collision!
    store.write_json("dispositions-1.json", {"items": [{"finding": "F-1", "action": "defer"}]})
    assert main(["--repo", str(repo), "done", "GH-305", "review"]) == 1

    # Scoped fix disposition triggers rework_fix and reopens Step.FIX cleanly!
    store.write_json(
        "dispositions-1.json",
        {
            "items": [
                {"finding": "R1-attack:F-1", "action": "fix"},
                {"finding": "R1-tests:F-1", "action": "defer"},
            ]
        },
    )
    assert main(["--repo", str(repo), "done", "GH-305", "review"]) == 1
    assert store.read().facts.get("rework_required_from_head") == head


def test_deterministic_commands_auto_pass_their_gates(
    python_bug_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`fixctl intake`, `fixctl verify` (after review), and `fixctl publish` auto-pass their gates cleanly."""
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert (
        main(
            [
                "--repo",
                str(repo),
                "intake",
                "GH-500",
                "--offline",
                "--title",
                "Streamlined UX",
                "--t0",
                "by_design",
            ]
        )
        == 0
    )
    capsys.readouterr()

    # Immediately after `fixctl intake`, `fixctl next` goes straight to `repro` (no redundant `done intake`!)
    assert main(["--repo", str(repo), "next", "GH-500"]) == 0
    out = capsys.readouterr().out
    assert "STEP: repro" in out

    # Explicit `done intake` remains idempotent
    assert main(["--repo", str(repo), "done", "GH-500", "intake"]) == 0

    assert main(["--repo", str(repo), "done", "GH-500", "repro"]) == 0
    assert main(["--repo", str(repo), "next", "GH-500"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-500", cfg.tickets_root)
    store.write_json(
        "review-R1-conclusion.json",
        {
            "review_id": "R1-conclusion",
            "kind": "conclusion",
            "head": None,
            "verdict": "approve",
            "findings": [],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-500", "review"]) == 0

    # `fixctl publish` auto-passes `publish` gate and marks ticket DONE!
    assert main(["--repo", str(repo), "publish", "GH-500"]) == 0
    st = store.read()
    assert st.stopped is not None and st.stopped["reason"] == "done"
    assert store.path("scorecard.json").is_file()
