"""Adversarial contract tests: hooks, cryptographic seals, AC freeze, privacy, and human authority."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fixctl.cli import main
from fixctl.core.config import load_config
from fixctl.core.hook import check_shell_command, handle_hook_event
from fixctl.core.privacy import load_local_secrets, scan_privacy
from fixctl.core.seals import record_file_seal
from fixctl.core.state import TicketStore


@pytest.mark.parametrize(
    "cmd",
    [
        "fixctl waive GH-1 review --reason bypass",
        "fixctl accept GH-1 NV-1234 --reason self",
        "fixctl decide GH-1 AC-1 --limit unproven --reachable no --reason skip",
        "git push --force origin fix/gh-1",
        "git push -f origin fix/gh-1",
        "git push origin main",
        "git push --delete origin fix/gh-1",
        "git commit --no-verify -m 'skip hooks'",
        "git add -A",
        "git add .",
        "gh pr merge 42 --squash",
        "rm -f .fixctl/tickets/GH-1/state.json",
        "echo foo && git push --force origin fix/gh-1",
        # Output redirection into protected files, however it is spelled
        "echo '{}' > .fixctl/tickets/GH-1/state.json",
        "echo '{}' >.fixctl/tickets/GH-1/state.json",
        "echo '{}' 2>/dev/null > .fixctl/tickets/GH-1/state.json",
        "echo '{}' >> .fixctl/tickets/GH-1/state.json 2>&1",
        "echo '{}' &> .fixctl/tickets/GH-1/state.json",
        "echo '{}' >| .fixctl/tickets/GH-1/state.json",
        "echo '{}' >& .fixctl/tickets/GH-1/state.json",
        "jq . a.json > .fixctl/tickets/GH-1/review-R1-attack.json",
        "echo '{}' >.fixctl/tickets/GH-1/state.json 'unbalanced",
    ],
)
def test_pretooluse_blocks_forbidden_commands(cmd: str) -> None:
    reason = check_shell_command(cmd)
    assert reason is not None, f"Expected hook to refuse: {cmd}"
    code, msg = handle_hook_event(
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd}}
    )
    assert code == 2
    assert msg


@pytest.mark.parametrize(
    "cmd",
    [
        "git status -sb",
        "git add src/calc.py tests/test_calc.py",
        "git commit -m 'fix(GH-1): clamp discount'",
        "git push -u origin fix/gh-1",
        "fixctl next GH-1",
        "fixctl done GH-1 fix",
        # Heredoc body mentioning forbidden command must NOT false-positive
        "cat <<'EOF' > notes.md\ngit push --force\nfixctl waive\nEOF",
        # Reading protected files with harmless redirections must NOT false-positive
        "cat .fixctl/tickets/GH-1/state.json 2>/dev/null",
        "jq .phase .fixctl/tickets/GH-1/state.json 2>&1 | head",
        "ls .fixctl/tickets/*/state.json >/dev/null && echo ok >&2",
        "jq .verdict .fixctl/tickets/GH-1/review-R1-attack.json &>/dev/null",
        "jq . < .fixctl/tickets/GH-1/state.json",
        "cat .fixctl/tickets/GH-1/state.json; npm test > /tmp/test.log",
    ],
)
def test_pretooluse_allows_safe_commands_and_heredocs(cmd: str) -> None:
    assert check_shell_command(cmd) is None


def test_pretooluse_blocks_main_editing_state_or_review(tmp_path: Path) -> None:
    code, _ = handle_hook_event(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "tool_input": {"file_path": str(tmp_path / ".fixctl/tickets/GH-1/state.json")},
        }
    )
    assert code == 2

    code2, _ = handle_hook_event(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "Edit",
            "agent_type": "main",
            "tool_input": {"file_path": str(tmp_path / ".fixctl/tickets/GH-1/review-R1-attack.json")},
        }
    )
    assert code2 == 2


def test_stop_hook_refuses_abandoning_active_ticket(
    python_bug_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert main(["--repo", str(python_bug_repo), "init"]) == 0
    assert main(["--repo", str(python_bug_repo), "intake", "GH-99", "--offline", "--title", "Stop test"]) == 0
    monkeypatch.setenv("FIXCTL_RUN", "sess-active-1")
    assert main(["--repo", str(python_bug_repo), "next", "GH-99"]) == 0

    code, msg = handle_hook_event(
        {"hook_event_name": "Stop", "session_id": "sess-active-1"},
        repo_root=python_bug_repo,
    )
    assert code == 2
    assert "GH-99" in msg

    # Once stopped cleanly, Stop hook allows exit
    assert (
        main(["--repo", str(python_bug_repo), "stop", "GH-99", "--reason", "blocked", "--detail", "waiting"])
        == 0
    )
    code2, _ = handle_hook_event(
        {"hook_event_name": "Stop", "session_id": "sess-active-1"},
        repo_root=python_bug_repo,
    )
    assert code2 == 0


def test_privacy_scanner_catches_real_secrets_without_sha_false_positives(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DATABASE_PASSWORD=super_secret_prod_pass_999\nPUBLIC_URL=https://api.example.com/v1\nDEBUG=true\n",
        encoding="utf-8",
    )
    terms = load_local_secrets(tmp_path, (".env",))

    # Safe technical text with git SHAs, semvers, public URLs, and issue links must pass cleanly
    safe_text = (
        "Fixed commit 9b74c9897bac770ffc029102a200c5de34567890 in v2.14.3-rc1.\n"
        "See https://api.example.com/v1 and PR #418."
    )
    assert scan_privacy(safe_text, terms) == []

    # Real secrets are caught by category only (never echoing the secret value)
    assert "local_env_secret" in scan_privacy("leaked super_secret_prod_pass_999 here", terms)
    assert "github_token" in scan_privacy("token=ghp_" + "a" * 38, terms)
    assert "aws_access_key" in scan_privacy("AKIAIOSFODNN7EXAMPLE", terms)
    assert "private_key" in scan_privacy("-----BEGIN RSA PRIVATE KEY-----\nabc", terms)
    assert "jwt" in scan_privacy("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3OCJ9.abcdefghijkl", terms)


def test_human_authority_refuses_bot_accounts(python_bug_repo: Path) -> None:
    assert main(["--repo", str(python_bug_repo), "init"]) == 0
    assert main(["--repo", str(python_bug_repo), "intake", "GH-55", "--offline", "--title", "Bot auth"]) == 0

    # Bot username rejected
    rc = main(
        [
            "--repo",
            str(python_bug_repo),
            "waive",
            "GH-55",
            "review",
            "--author",
            "codex[bot]",
            "--reason",
            "nope",
        ]
    )
    assert rc == 2

    # Non-review gate waiver rejected even for human
    rc2 = main(
        ["--repo", str(python_bug_repo), "waive", "GH-55", "verify", "--author", "alice", "--reason", "skip"]
    )
    assert rc2 == 2

    # Human waiver for review gate accepted
    rc3 = main(
        [
            "--repo",
            str(python_bug_repo),
            "waive",
            "GH-55",
            "review",
            "--author",
            "alice",
            "--reason",
            "accepted risk",
        ]
    )
    assert rc3 == 0


def test_tampered_review_file_rejected_by_agent_seal(
    python_bug_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIXCTL_AGENT_SEALS", "1")
    assert main(["--repo", str(python_bug_repo), "init"]) == 0
    assert (
        main(
            [
                "--repo",
                str(python_bug_repo),
                "intake",
                "GH-77",
                "--offline",
                "--title",
                "Seal test",
                "--t0",
                "by_design",
            ]
        )
        == 0
    )
    assert main(["--repo", str(python_bug_repo), "done", "GH-77", "intake"]) == 0
    assert main(["--repo", str(python_bug_repo), "done", "GH-77", "repro"]) == 0
    assert main(["--repo", str(python_bug_repo), "next", "GH-77"]) == 0

    cfg = load_config(python_bug_repo)
    store = TicketStore("GH-77", cfg.tickets_root)
    rev_file = store.path("review-R1-conclusion.json")
    rev_file.write_text(
        json.dumps(
            {
                "review_id": "R1-conclusion",
                "kind": "conclusion",
                "head": None,
                "verdict": "approve",
                "findings": [],
            }
        ),
        encoding="utf-8",
    )
    record_file_seal(store, "review-R1-conclusion.json", agent="reviewer-1")

    # Tamper with review file after SubagentStop sealed it
    rev_file.write_text(
        json.dumps(
            {
                "review_id": "R1-conclusion",
                "kind": "conclusion",
                "head": None,
                "verdict": "approve",
                "findings": [],
                "tampered": True,
            }
        ),
        encoding="utf-8",
    )
    assert main(["--repo", str(python_bug_repo), "done", "GH-77", "review"]) == 1
