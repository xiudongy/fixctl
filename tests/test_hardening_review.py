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
from fixctl.core.hook import _extract_review_file, check_shell_command, handle_hook_event
from fixctl.core.privacy import load_local_secrets, scan_privacy
from fixctl.core.seals import seals_enforced
from fixctl.core.state import ReviewIssue, TicketStore, utc_now
from tests.conftest import check_unchanged_tests, git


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


def test_required_seals_cannot_be_disabled_via_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIXCTL_AGENT_SEALS", "0")
    cfg = FixctlConfig(repo_root=tmp_path, governance=GovernanceConfig(require_seals=True))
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
    assert {Path(agent).stem for agent in res["agents"]} == {
        "fixctl-reproducer",
        "fixctl-builder",
        "fixctl-scanner",
        "fixctl-fixer",
        "fixctl-reviewer",
        "fixctl-harvester",
    }
    assert (tmp_path / ".claude" / "agents" / "fixctl-builder.md").is_file()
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
    path = repo / ".fixctl.toml"
    path.write_text(path.read_text().replace("[verifier]", '[verifier]\ncost = "expensive"'))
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
    from fixctl.core.models import Tier

    with store.transaction() as st:
        st.tier = Tier.T2
    check_unchanged_tests(repo, "GH-305")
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


@pytest.mark.parametrize(
    "cmd",
    [
        "cat <<'EOF' | bash\ngit push --force origin main\nEOF",
        "cat <<'EOF' | python3\nopen('.fixctl/tickets/GH-1/state.json','w').write('{}')\nEOF",
        "node <<'EOF'\nrequire('fs').writeFileSync('.fixctl/tickets/GH-1/state.json','{}')\nEOF",
        "env -u FOO git push --force origin main",
        "env -u FIXCTL_AGENT_SEALS fixctl done GH-1 fix",
        "env -S 'git push --force origin main'",
        "sudo -u root git push --force origin main",
        "nice -n 10 git push --force origin main",
        "unset FIXCTL_AGENT_SEALS && fixctl done GH-1 fix",
        "declare -x FIXCTL_AGENT_SEALS=0",
        "bash -xc 'git push --force origin main'",
        "bash -euo pipefail -c 'git push --force origin main'",
        "uv run --no-sync fixctl waive GH-1 review --reason bypass",
        "uv --directory . run --with pytest fixctl waive GH-1 review --reason bypass",
        "python3.13 -c \"open('.fixctl/tickets/GH-1/state.json','w').write('{}')\"",
        "python3 -mfixctl waive GH-1 review --reason bypass",
        "python3 -m fixctl.cli waive GH-1 review --reason bypass",
        "sed -i.bak 's/false/true/' .fixctl/tickets/GH-1/state.json",
        "sed --in-place 's/false/true/' .fixctl/tickets/GH-1/state.json",
        "git config core.hooksPath /dev/null",
        "git config --local core.hooksPath /dev/null",
        "git --config-env=core.hooksPath=X commit -m 'bypass'",
        "git push --force-with-lease=refs/heads/fix/gh-1 origin fix/gh-1",
        'echo "$(git push --force origin main)"',
        "echo `git push --force origin main`",
        "> .fixctl/tickets/GH-1/state.json",
        "echo '{}' >> .fixctl/tickets/GH-1/state.json",
        "echo '{}' &> .fixctl/tickets/GH-1/state.json",
        "cd .fixctl/tickets/GH-1 && rm state.json",
        "cd .fixctl/tickets/GH-1 && echo '{}' > state.json",
        "cd .fixctl/tickets/GH-1 && python3 -c \"open('foo/bar'); open('state.json','w').write('{}')\"",
        "gh -R org/repo pr merge 42",
        "gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
    ],
)
def test_pretooluse_blocks_advanced_shell_bypasses(cmd: str) -> None:
    assert check_shell_command(cmd) is not None, f"Expected PreToolUse to block: {cmd}"


@pytest.mark.parametrize(
    "cmd",
    [
        "cat .fixctl/tickets/GH-1/state.json 2>/dev/null",
        "jq '.step' .fixctl/tickets/GH-1/state.json 2>&1",
        "jq '.count > 0' .fixctl/tickets/GH-1/state.json",
        "sed -n '1,20p' .fixctl/tickets/GH-1/state.json",
        "git commit -m 'fix: arrow -> state.json'",
        "git commit -m 'fix: arrow -> .fixctl/tickets/GH-1/state.json'",
        "git commit -m 'fix: preserve $(git push --force) in single quotes'",
        "cp fixtures/app_state.json /tmp/out.json",
        "cp fixtures/state.json /tmp/out.json",
        "python3 -c \"import json; print(json.load(open('fixtures/state.json')))\"",
        "gh pr comment 42 --body 'ready for pr merge'",
        "gh issue create --title 'do not gh pr merge' --body 'pr merge'",
        "git config --get core.hooksPath",
        "git config core.hooksPath",
        "bash scripts/run.sh -c config.yaml",
        'echo "$(git status -sb)"',
    ],
)
def test_pretooluse_allows_read_only_state_and_non_ticket_files(cmd: str) -> None:
    assert check_shell_command(cmd) is None, f"Unexpectedly refused safe command: {cmd}"


def test_write_tool_guardrail_scoping_and_multi_runtime_reviewer(tmp_path: Path) -> None:
    # Reviewer using Codex/Antigravity payload keys (`subagent_type` / `type_name`) is allowed to write review files
    for key in ("agent_type", "subagent_type", "type_name", "role"):
        code, msg = handle_hook_event(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                key: "fixctl-reviewer",
                "tool_input": {"file_path": str(tmp_path / ".fixctl/tickets/GH-1/review-R1-attack.json")},
            },
            repo_root=tmp_path,
        )
        assert code == 0, f"Expected reviewer via {key} to be allowed, got: {msg}"

    # Editing an unrelated project fixture named review-*.json or state.json outside .fixctl is allowed
    code_rev, _ = handle_hook_event(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "agent_type": "main",
            "tool_input": {"file_path": str(tmp_path / "tests/fixtures/review-sample.json")},
        },
        repo_root=tmp_path,
    )
    assert code_rev == 0

    code_state, _ = handle_hook_event(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "agent_type": "main",
            "tool_input": {"file_path": str(tmp_path / "tests/fixtures/state.json")},
        },
        repo_root=tmp_path,
    )
    assert code_state == 0

    # Sibling directory prefix collision (`.fixctl/tickets2/state.json` outside tickets_root, still under `.fixctl`)
    # vs completely unrelated prefix collision (`tickets2/state.json` with custom ticket_dir)
    (tmp_path / ".fixctl.toml").write_text('ticket_dir = "custom_tickets"\n', encoding="utf-8")
    code_col, _ = handle_hook_event(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "agent_type": "main",
            "tool_input": {"file_path": str(tmp_path / "custom_tickets2/GH-1/state.json")},
        },
        repo_root=tmp_path,
    )
    assert code_col == 0


def test_subagent_stop_only_seals_head_for_actual_fixer(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-505", "--offline", "--title", "Seal role isolation"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-505", cfg.tickets_root)
    wt = Path(store.read().worktree or "")
    (wt / "src/calc.py").write_text("def apply_discount(p, d):\n    return p\n", encoding="utf-8")
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "unauthorized commit")

    # Non-fixer `fixctl-*` subagents MUST NOT seal commits even though their names contain `fix`
    for non_fixer in ("fixctl-reproducer", "fixctl-scanner", "fixctl-harvester"):
        code, _ = handle_hook_event(
            {
                "hook_event_name": "SubagentStop",
                "type_name": non_fixer,
                "conversation_id": f"conv-{non_fixer}",
                "prompt": f"ticket GH-505; ticket dir {store.dir}; worktree {wt}",
            },
            repo_root=repo,
        )
        assert code == 0
        assert not store.read().seals.get("heads"), f"{non_fixer} must not seal fixer HEAD!"

    # Actual `fixctl-fixer` DOES seal HEAD
    code_fix, _ = handle_hook_event(
        {
            "hook_event_name": "SubagentStop",
            "type_name": "fixctl-fixer",
            "conversation_id": "conv-fixer",
            "prompt": f"ticket GH-505; ticket dir {store.dir}; worktree {wt}",
        },
        repo_root=repo,
    )
    assert code_fix == 0
    assert len(store.read().seals.get("heads", [])) == 1


def test_extract_review_file_ignores_non_review_json() -> None:
    brief = "do not write state.json; write /tmp/tickets/GH-1/review-R1-attack.json"
    assert _extract_review_file(brief) == "review-R1-attack.json"
    assert _extract_review_file("write /tmp/tickets/GH-1/state.json") is None


def test_hooks_handle_corrupt_config_and_state_gracefully(tmp_path: Path) -> None:
    # Corrupt .fixctl.toml must not crash PreToolUse (still blocks dangerous commands with default_branch="main")
    (tmp_path / ".fixctl.toml").write_text("not = [valid toml", encoding="utf-8")
    code, msg = handle_hook_event(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git push --force origin main"},
        },
        repo_root=tmp_path,
    )
    assert code == 2
    assert msg

    # Corrupt legacy ticket state.json must not crash Stop hook
    (tmp_path / ".fixctl.toml").write_text("", encoding="utf-8")
    corrupt_dir = tmp_path / ".fixctl" / "tickets" / "GH-CORRUPT"
    corrupt_dir.mkdir(parents=True, exist_ok=True)
    (corrupt_dir / "state.json").write_text("{broken json", encoding="utf-8")
    stop_code, _ = handle_hook_event(
        {"hook_event_name": "Stop", "session_id": "sess-1"},
        repo_root=tmp_path,
    )
    assert stop_code == 0
