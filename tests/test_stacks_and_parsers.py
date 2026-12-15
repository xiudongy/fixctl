"""Tests for language-agnostic presets, monorepo detection, test parsers, revise floors, and runtime setup."""

from __future__ import annotations

import json
from pathlib import Path

from fixctl.adapters.runtime import setup_runtime
from fixctl.adapters.stack import detect_repo_config
from fixctl.adapters.tracker import GitHubCommentChannel
from fixctl.core.config import load_config
from fixctl.core.models import RevisionTrack
from fixctl.core.revise import assess_revision_delta
from fixctl.core.risk import analyze_risk
from fixctl.core.test_parser import parse_go_test_json, parse_junit_xml
from tests.conftest import git, init_git_repo


def test_detects_monorepo_with_ts_go_python_java(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "polyglot-mono")
    (repo / "pnpm-workspace.yaml").write_text("packages:\n  - 'apps/*'\n  - 'services/*'\n", encoding="utf-8")

    # TS Vitest app
    web = repo / "apps" / "web"
    web.mkdir(parents=True)
    (web / "package.json").write_text(
        json.dumps({"name": "@mono/web", "devDependencies": {"vitest": "^2.0.0"}}), encoding="utf-8"
    )
    (repo / "pnpm-lock.yaml").write_text("lockfileVersion: 9\n", encoding="utf-8")

    # Go service
    api = repo / "services" / "api"
    api.mkdir(parents=True)
    (api / "go.mod").write_text("module example.com/api\n\ngo 1.23\n", encoding="utf-8")

    # Python worker
    worker = repo / "services" / "worker"
    worker.mkdir(parents=True)
    (worker / "pyproject.toml").write_text('[project]\nname = "worker"\n', encoding="utf-8")
    (worker / "uv.lock").write_text("", encoding="utf-8")

    # Java service
    billing = repo / "services" / "billing"
    billing.mkdir(parents=True)
    (billing / "pom.xml").write_text("<project></project>\n", encoding="utf-8")

    cfg = detect_repo_config(repo)
    by_path = {p.path: p for p in cfg.packages}
    assert by_path["apps/web"].preset == "typescript"
    assert "vitest" in by_path["apps/web"].test_cmd
    assert by_path["services/api"].preset == "go"
    assert "go test -json" in by_path["services/api"].test_cmd
    assert by_path["services/worker"].preset == "python"
    assert "uv run pytest" in by_path["services/worker"].test_cmd
    assert by_path["services/billing"].preset == "java"
    assert "mvn" in by_path["services/billing"].test_cmd


def test_junit_and_go_json_parsers(tmp_path: Path) -> None:
    xml_path = tmp_path / "report.xml"
    xml_path.write_text(
        '<testsuite name="pytest" tests="3" failures="1" skipped="1">'
        '<testcase classname="test_a" name="test_ok"/>'
        '<testcase classname="test_a" name="test_bad"><failure message="assert 1 == 2">boom</failure></testcase>'
        '<testcase classname="test_a" name="test_skip"><skipped/></testcase>'
        "</testsuite>",
        encoding="utf-8",
    )
    suite = parse_junit_xml(xml_path)
    assert suite is not None
    assert (suite.total, suite.passed, suite.failed, suite.skipped) == (3, 1, 1, 1)
    assert suite.failed_names() == ["test_a::test_bad"]

    go_out = "\n".join(
        [
            json.dumps({"Action": "run", "Package": "pkg/inv", "Test": "TestRound"}),
            json.dumps(
                {"Action": "output", "Package": "pkg/inv", "Test": "TestRound", "Output": "got -1 want 0\n"}
            ),
            json.dumps({"Action": "fail", "Package": "pkg/inv", "Test": "TestRound"}),
            json.dumps({"Action": "pass", "Package": "pkg/inv", "Test": "TestTax"}),
        ]
    )
    go_suite = parse_go_test_json(go_out)
    assert go_suite is not None
    assert (go_suite.total, go_suite.passed, go_suite.failed) == (2, 1, 1)
    assert go_suite.failed_names() == ["pkg/inv::TestRound"]


def test_risk_escalation_and_revise_hard_floors(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "risk-repo")
    (repo / "src").mkdir()
    (repo / "src" / "auth.ts").write_text(
        "export function checkRole(r: string) { return r === 'user'; }\n", encoding="utf-8"
    )
    git(repo, "add", "src/auth.ts")
    git(repo, "commit", "-m", "init")
    base = git(repo, "rev-parse", "HEAD")

    # Auth edit escalates to T2
    (repo / "src" / "auth.ts").write_text(
        "export function checkRole(r: string) { return r === 'admin'; }\n", encoding="utf-8"
    )
    git(repo, "add", "src/auth.ts")
    git(repo, "commit", "-m", "update permission check")
    h1 = git(repo, "rev-parse", "HEAD")

    cfg = load_config(repo)
    r1 = analyze_risk(repo, base, h1, cfg)
    assert any("auth_permission" in reason for reason in r1.reasons)
    assert "auth_permission" in r1.risk_hits

    # Schema migration escalates to T3 AND forces revise Hard Floor = FULL even with human_no_proof=True
    (repo / "migrations").mkdir()
    (repo / "migrations" / "001_add_index.sql").write_text(
        "CREATE INDEX idx_u ON users(id);\n", encoding="utf-8"
    )
    git(repo, "add", "migrations/001_add_index.sql")
    git(repo, "commit", "-m", "add migration")
    h2 = git(repo, "rev-parse", "HEAD")

    r2 = analyze_risk(repo, base, h2, cfg)
    assert any("migration" in reason for reason in r2.reasons)

    rev_assess = assess_revision_delta(
        repo,
        h1,
        h2,
        {"root"},
        cfg,
        requested_track=RevisionTrack.UNIT,
        human_no_proof=True,
    )
    assert rev_assess.effective_track == RevisionTrack.FULL
    assert rev_assess.hard_floor_reasons


def test_github_comment_channel_parses_human_commands(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    ch = GitHubCommentChannel(cfg)
    body = (
        "Looks good overall!\n"
        "/fixctl accept NV-3a2b: pre-existing flaky test tracked in #500\n"
        "/fixctl decide AC-2 unproven no: requires external bank sandbox\n"
        "/fixctl revise unit --no-proof: extract helper function\n"
    )
    cmds = ch.parse_commands(body)
    assert [c.kind for c in cmds] == ["accept", "decide", "revise"]
    assert cmds[0].target == "NV-3a2b"
    assert cmds[1].target == "AC-2" and cmds[1].options["reachable"] is False
    assert cmds[2].target == "unit" and cmds[2].options["no_proof"] is True


def test_runtime_setup_installs_skill_and_merges_hooks_idempotently(tmp_path: Path) -> None:
    # Pre-populate existing user hook to verify non-destructive merge
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Custom", "hooks": [{"type": "command", "command": "echo hi"}]}
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    res = setup_runtime("claude", tmp_path, scope="project")
    assert Path(res["skill_dir"]).joinpath("SKILL.md").is_file()
    settings = json.loads(Path(res["settings"]).read_text(encoding="utf-8"))
    assert settings["env"]["FIXCTL_AGENT_SEALS"] == "1"
    # Existing user hook preserved
    assert any(e.get("matcher") == "Custom" for e in settings["hooks"]["PreToolUse"])
    # Running setup a second time stays idempotent
    setup_runtime("claude", tmp_path, scope="project")
    settings2 = json.loads(Path(res["settings"]).read_text(encoding="utf-8"))
    fixctl_entries = [
        e
        for e in settings2["hooks"]["PreToolUse"]
        if any(h.get("command") == "fixctl hook" for h in e.get("hooks", []))
    ]
    assert len(fixctl_entries) == 1
