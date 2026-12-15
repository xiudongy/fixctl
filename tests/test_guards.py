"""Portable guards from the previous CLI, run against the new kernel."""

from pathlib import Path

import pytest

from fixctl.core.privacy import load_local_secrets, scan_privacy
from fixctl.core.shell import check_shell_command
from fixctl.runtime import handle_hook_event
from fixctl.store import number as _gh_issue_number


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


def test_gh_issue_number_with_comment_anchor_and_privacy_env_comments(tmp_path: Path) -> None:
    assert _gh_issue_number("https://github.com/org/repo/issues/418#issuecomment-999999") == "418"

    (tmp_path / ".env").write_text("API_SECRET=my_real_secret_val # prod comment\n", encoding="utf-8")
    terms = load_local_secrets(tmp_path, (".env",))
    assert "local_env_secret" in scan_privacy("leaked my_real_secret_val", terms)
    assert "url_credentials" in scan_privacy("postgres://admin:supersecret123@db.internal:5432/app", terms)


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
