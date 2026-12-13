"""Comprehensive tests for fixctl v4 universal pillars:
1. Stateless short-context rework packs + risk-aware 3-tier model routing
2. Pattern-triggered self-learning checklists + pre-review deterministic test-quality gate
3. Parallel disjoint fix shards + safe `fixctl rebase` + native Antigravity hook protocol & role leases
   + intake duplicate PR detection & remote user detection.
"""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fixctl.adapters.runtime import setup_runtime
from fixctl.cli import main as cli_main
from fixctl.core.config import FixctlConfig, GovernanceConfig, ModelsConfig
from fixctl.core.context_pack import match_domain_checklists
from fixctl.core.engine import (
    compute_next,
    issue_role_lease,
    list_role_leases,
    rebase_ticket,
    revoke_role_lease,
    run_done_gate,
)
from fixctl.core.git_ops import current_head, detect_remote_user, run_git
from fixctl.core.harvest import collect_harvest, promote_checklists
from fixctl.core.hook import handle_hook_event, run_hook_from_stdin
from fixctl.core.models import ReviewKind, Step, StopReason, Tier
from fixctl.core.state import ReviewIssue, TicketStore, utc_now
from tests.conftest import check_unchanged_tests


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "dev@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Dev"], check=True)
    (repo / "src").mkdir()
    (repo / "src" / "alpha.py").write_text("def alpha(x):\n    return x + 1\n", encoding="utf-8")
    (repo / "src" / "beta.py").write_text("def beta(y):\n    return y * 2\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    (repo / ".fixctl.toml").write_text(
        'version = 1\n\n[project]\nname = "demo"\ndefault_branch = "main"\n\n'
        '[tracker]\nprovider = "local"\n\n[forge]\nprovider = "local"\n\n'
        "[governance]\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    return repo


def _pass_prereqs_through_scope(repo: Path, ticket: str, scope_payload: dict[str, Any]) -> tuple[TicketStore, str]:
    assert cli_main(["--repo", str(repo), "intake", ticket, "--offline", "--title", "Demo bug"]) == 0
    store = TicketStore(ticket, repo / ".fixctl" / "tickets")
    state = store.read()
    base = state.base_sha
    store.write_json(
        "ac.json",
        {"items": [{"id": "AC-1", "kind": "defect", "level": "unit", "description": "alpha works"}]},
    )
    store.path("repro").mkdir(exist_ok=True)
    store.path("repro/run.sh").write_text("python3 -c 'from src.alpha import alpha; assert alpha(1) == 3'\n")
    assert cli_main(["--repo", str(repo), "verify", ticket, "--side", "base"]) == 0
    assert cli_main(["--repo", str(repo), "done", ticket, "repro"]) == 0
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base,
            "first_wrong_decision": {
                "file": "src/alpha.py",
                "line": 2,
                "sha": base,
                "why": "returns x + 1 instead of x + 2",
            },
            "affected_acs": ["AC-1"],
            "evidence": [f"src/alpha.py:2@{base}"],
        },
    )
    assert cli_main(["--repo", str(repo), "done", ticket, "diagnose"]) == 0
    store.write_json("scope.json", scope_payload)
    return store, base


# ---------------------------------------------------------------------------
# Pillar 1: Risk-Aware Model Routing + Stateless Short-Context Rework Pack
# ---------------------------------------------------------------------------


def test_risk_aware_model_routing_preserves_critical_nodes() -> None:
    models = ModelsConfig()
    # Repro: T1 stays medium, T2/T3 or retried repro escalates to high
    assert "effort=medium" in models.for_role("reproducer", tier=Tier.T1)
    assert "effort=high" in models.for_role("reproducer", tier=Tier.T2)
    assert "effort=high" in models.for_role("reproducer", tier=Tier.T3)
    assert "effort=high" in models.for_role("reproducer", tier=Tier.T1, failed_attempts=1)

    # Reviewer: full attack is high; bounded low-risk delta is medium; high-risk or T3 delta stays high!
    assert "effort=high" in models.for_role("reviewer", tier=Tier.T1, delta=False, review_kind="attack")
    assert "effort=medium" in models.for_role("reviewer", tier=Tier.T1, delta=True, review_kind="attack", high_risk=False)
    assert "effort=high" in models.for_role("reviewer", tier=Tier.T2, delta=True, review_kind="attack", high_risk=True)
    assert "effort=high" in models.for_role("reviewer", tier=Tier.T3, delta=True, review_kind="attack", high_risk=False)
    assert "effort=medium" in models.for_role("reviewer", tier=Tier.T1, review_kind="tests")
    assert "effort=high" in models.for_role("reviewer", tier=Tier.T1, review_kind="tests", failed_attempts=1)

    # Fixer: core/rework stays high; low-risk non-core shard may use medium
    assert "effort=high" in models.for_role("fixer", tier=Tier.T2, rework=True)
    assert "effort=medium" in models.for_role("fixer", tier=Tier.T2, shard_tier="medium", high_risk=False)
    assert "effort=high" in models.for_role("fixer", tier=Tier.T2, shard_tier="medium", high_risk=True)


def test_stateless_rework_pack_and_fresh_session(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    from fixctl.core.config import load_config

    path = repo / ".fixctl.toml"
    path.write_text(path.read_text() + '\n[verifier]\ncost="expensive"\n')
    # Add a checklist matching src/alpha.py
    cl_dir = repo / ".fixctl" / "checklists"
    cl_dir.mkdir(parents=True, exist_ok=True)
    (cl_dir / "alpha.md").write_text(
        "<!-- globs: src/alpha.py -->\n# Alpha Checklist\n- Always validate x >= 0\n",
        encoding="utf-8",
    )
    base = current_head(repo)
    store, base = _pass_prereqs_through_scope(
        repo,
        "GH-101",
        {
            "hits": [],
            "fix_plan": [{"file": "src/alpha.py", "line": 2, "sha": base, "change": "return x + 2"}],
        },
    )
    assert cli_main(["--repo", str(repo), "done", "GH-101", "scope"]) == 0

    # Commit a fix in worktree
    state = store.read()
    wt = Path(state.worktree)
    (wt / "src" / "alpha.py").write_text("def alpha(x):\n    return x + 2\n", encoding="utf-8")
    run_git(wt, "add", "src/alpha.py")
    run_git(wt, "commit", "-m", "fix alpha")
    head1 = current_head(wt)

    store.write_json("risk.json", {"head_sha": head1, "recommended_tier": "T2", "triggers": []})
    store.write_json("related.json", {"head_sha": head1, "passed": True, "new_failures": []})
    check_unchanged_tests(repo, "GH-101")
    assert cli_main(["--repo", str(repo), "done", "GH-101", "fix"]) == 0

    # Issue R1 review, write findings (F-1 fix, F-2 defer), trigger rework_fix
    cfg = load_config(repo)
    _ = compute_next(store, cfg)
    store.write_json(
        "review-R1-attack.json",
        {
            "review_id": "R1-attack",
            "kind": "attack",
            "head": head1,
            "verdict": "changes_requested",
            "findings": [
                {
                    "id": "F-1",
                    "severity": "high",
                    "file": "src/alpha.py",
                    "line": 2,
                    "summary": "Negative input unhandled",
                    "evidence": "alpha(-1) returns 1 instead of raising ValueError",
                },
                {
                    "id": "F-2",
                    "severity": "low",
                    "file": "src/beta.py",
                    "line": 1,
                    "summary": "Minor naming nit",
                    "evidence": "deferred nit",
                },
            ],
        },
    )
    store.write_json(
        "review-R1-tests.json",
        {"review_id": "R1-tests", "kind": "tests", "head": head1, "verdict": "approve", "findings": []},
    )
    store.write_json(
        "dispositions-1.json",
        {
            "round": 1,
            "head": head1,
            "items": [
                {"finding": "R1-attack:F-1", "action": "fix", "evidence": "add ValueError check"},
                {"finding": "R1-attack:F-2", "action": "defer", "evidence": "out of scope nit"},
            ],
        },
    )
    outcome = run_done_gate(store, Step.REVIEW, cfg)
    assert not outcome.passed
    assert outcome.next_action == "rework_fix"

    nxt = compute_next(store, cfg)
    assert nxt.step == Step.FIX
    assert nxt.action == "rework_fix"
    assert nxt.session == "fresh"
    assert "SESSION: fresh" in nxt.format_text()
    assert "rework-pack-R1.md" in nxt.brief

    rw_md = store.path("rework-pack-R1.md").read_text(encoding="utf-8")
    assert "R1-attack:F-1" in rw_md
    assert "Negative input unhandled" in rw_md
    assert "Always validate x >= 0" in rw_md  # matched checklist injected
    assert "R1-attack:F-2" not in rw_md  # deferred finding excluded


# ---------------------------------------------------------------------------
# Pillar 2: Pattern-Triggered Checklists + Pre-Review Deterministic Gate
# ---------------------------------------------------------------------------


def test_pattern_triggered_checklists_and_secret_safe_harvest(tmp_path: Path) -> None:
    cl_dir = tmp_path / "checklists"
    cl_dir.mkdir()
    (cl_dir / "email.md").write_text(
        "<!-- match_regex: /api/object/data/(?:full|thumbs)/ -->\n# Email Assets\n- Sign thumbnails.\n",
        encoding="utf-8",
    )
    (cl_dir / "sql.md").write_text(
        "<!-- risk_triggers: sql_query_mutation -->\n# SQL Hygiene\n- Filter soft-deleted rows.\n",
        encoding="utf-8",
    )
    (cl_dir / "unused.md").write_text(
        "<!-- globs: billing/** -->\n# Billing\n- Never round early.\n",
        encoding="utf-8",
    )

    matched = match_domain_checklists(
        cl_dir,
        ["src/report.js"],
        diff_text='<img src="/api/object/data/thumbs/foo.jpg">',
        risk_triggers=["sql_query_mutation"],
    )
    names = [m["file"] for m in matched]
    assert "email.md" in names
    assert "sql.md" in names
    assert "unused.md" not in names

    # Harvest supports both `summary` and `title`, strips secrets, and emits risk_triggers
    store = TicketStore("GH-202", tmp_path / "tickets")
    with store.transaction() as st:
        st.reviews.append(
            ReviewIssue(
                id="R1-attack",
                kind=ReviewKind.ATTACK.value,
                round=1,
                head="abc123",
                file="review-R1-attack.json",
                issued_at=utc_now(),
            )
        )
    store.write_json("risk.json", {"triggers": ["concurrency_lock", "sql_query_mutation"]})
    store.write_json(
        "review-R1-attack.json",
        {
            "review_id": "R1-attack",
            "kind": "attack",
            "head": "abc123",
            "verdict": "changes_requested",
            "findings": [
                {
                    "id": "F-1",
                    "severity": "high",
                    "file": "src/worker.js",
                    "summary": "Check wroteRow() on CAS update before returning settled",
                },
                {
                    "id": "F-2",
                    "severity": "high",
                    "file": "src/worker.js",
                    "summary": "Leaked key AKIAIOSFODNN7EXAMPLE",
                },
            ],
        },
    )
    harvest = collect_harvest(store)
    summaries = [c["summary"] for c in harvest["candidates"] if c["kind"] == "shape"]
    assert any("Check wroteRow()" in s for s in summaries)
    assert not any("AKIAIOSFODNN7" in s for s in summaries)

    promoted = promote_checklists(store, tmp_path / "promoted")
    assert len(promoted) == 1
    body = Path(promoted[0]).read_text(encoding="utf-8")
    assert "<!-- globs: **/worker.js -->" in body
    assert "<!-- risk_triggers: concurrency_lock, sql_query_mutation -->" in body
    assert "Check wroteRow()" in body


def test_pre_review_deterministic_test_quality_gate_blocks_high_findings(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    base = current_head(repo)
    store, base = _pass_prereqs_through_scope(
        repo,
        "GH-203",
        {"hits": [], "fix_plan": [{"file": "src/alpha.py", "line": 2, "sha": base, "change": "return x + 2"}]},
    )
    assert cli_main(["--repo", str(repo), "done", "GH-203", "scope"]) == 0

    state = store.read()
    wt = Path(state.worktree)
    (wt / "src" / "alpha.py").write_text("def alpha(x):\n    return x + 2\n", encoding="utf-8")
    run_git(wt, "add", "src/alpha.py")
    run_git(wt, "commit", "-m", "fix alpha")
    head = current_head(wt)

    store.write_json("risk.json", {"head_sha": head, "recommended_tier": "T1", "triggers": []})
    store.write_json("related.json", {"head_sha": head, "passed": True, "new_failures": []})

    # Write a blocking high-severity test-quality finding for `head`
    store.write_json(
        "test-quality.json",
        {
            "head_sha": head,
            "passed": False,
            "findings": [
                {"severity": "high", "code": "BASE_NOT_FAILING", "detail": "new test passes on base"}
            ],
        },
    )
    cfg = FixctlConfig(repo_root=repo, governance=GovernanceConfig())
    out_fail = run_done_gate(store, Step.FIX, cfg)
    assert not out_fail.passed
    assert any("pre-review test-quality gate failed" in r for r in out_fail.reasons)

    # Every fix requires test quality on this head.
    store.path("test-quality.json").unlink()
    out_missing = run_done_gate(store, Step.FIX, cfg)
    assert not out_missing.passed
    assert any("missing test-quality.json" in r for r in out_missing.reasons)

    # Passing test-quality.json unblocks gate_fix
    store.write_json("test-quality.json", {"head_sha": head, "passed": True, "findings": []})
    out_ok = run_done_gate(store, Step.FIX, cfg)
    assert out_ok.passed


# ---------------------------------------------------------------------------
# Pillar 3: Parallel Shards + Safe `fixctl rebase` + Antigravity Hook & Leases
# ---------------------------------------------------------------------------


def test_parallel_disjoint_shards_validation_and_dispatch(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    base = current_head(repo)
    # 1) Overlapping shards MUST fail scope gate
    store, base = _pass_prereqs_through_scope(
        repo,
        "GH-301",
        {
            "hits": [],
            "fix_plan": [
                {"file": "src/alpha.py", "line": 2, "sha": base, "change": "fix alpha"},
                {"file": "src/beta.py", "line": 2, "sha": base, "change": "fix beta"},
            ],
            "shards": [
                {"id": "a", "files": ["src/alpha.py", "src/beta.py"], "contract": "alpha"},
                {"id": "b", "files": ["src/beta.py"], "contract": "beta"},
            ],
        },
    )
    cfg = FixctlConfig(
        repo_root=repo,
        governance=GovernanceConfig(),
    )
    overlap_res = run_done_gate(store, Step.SCOPE, cfg)
    assert not overlap_res.passed
    assert any("overlap" in r for r in overlap_res.reasons)

    # 2) Disjoint shards pass scope gate and emit PARALLEL TASKS on Step.FIX
    store.write_json(
        "scope.json",
        {
            "hits": [],
            "fix_plan": [
                {"file": "src/alpha.py", "line": 2, "sha": base, "change": "fix alpha"},
                {"file": "src/beta.py", "line": 2, "sha": base, "change": "fix beta"},
            ],
            "shards": [
                {"id": "alpha", "files": ["src/alpha.py"], "contract": "alpha(x) returns x+2", "tier": "high"},
                {"id": "beta", "files": ["src/beta.py"], "contract": "beta(y) calls alpha", "tier": "medium"},
            ],
        },
    )
    ok_res = run_done_gate(store, Step.SCOPE, cfg)
    assert ok_res.passed

    nxt = compute_next(store, cfg)
    assert nxt.step == Step.FIX
    assert nxt.action == "parallel_fix"
    assert nxt.session == "fresh"
    assert len(nxt.parallel_tasks) == 2
    assert nxt.parallel_tasks[0]["id"] == "fix-alpha"
    assert "effort=high" in nxt.parallel_tasks[0]["agent_line"]
    assert nxt.parallel_tasks[1]["id"] == "fix-beta"
    assert "effort=medium" in nxt.parallel_tasks[1]["agent_line"]
    assert store.path("context-pack-fix-alpha.md").is_file()
    assert "DO NOT edit these files" in store.path("context-pack-fix-alpha.md").read_text(encoding="utf-8")


def test_rebase_ticket_clean_and_conflict_abort(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    base = current_head(repo)
    store, base = _pass_prereqs_through_scope(
        repo,
        "GH-302",
        {"hits": [], "fix_plan": [{"file": "src/alpha.py", "line": 2, "sha": base, "change": "fix alpha"}]},
    )
    state = store.read()
    wt = Path(state.worktree)
    (wt / "src" / "alpha.py").write_text("def alpha(x):\n    return x + 2\n", encoding="utf-8")
    run_git(wt, "add", "src/alpha.py")
    run_git(wt, "commit", "-m", "fix alpha")

    # Advance main on an unrelated file (`README.md`) and stop ticket with stale_base
    (repo / "README.md").write_text("# Demo updated\n", encoding="utf-8")
    run_git(repo, "add", "README.md")
    run_git(repo, "commit", "-m", "upstream docs change")
    new_main = current_head(repo)
    with store.transaction() as st:
        st.stop(StopReason.STALE_BASE, "main moved")

    cfg = FixctlConfig(repo_root=repo)
    res = rebase_ticket(store, cfg, onto_ref="main", fetch=False)
    assert res["ok"] is True
    assert res["rebased"] is True
    assert res["base_sha"] == new_main

    updated = store.read()
    assert updated.base_sha == new_main
    assert updated.facts["original_base_sha"] == base
    assert len(updated.facts["rebase_history"]) == 1
    assert updated.stopped is None  # stale_base cleared!
    # Diff from re-anchored base to head contains ONLY src/alpha.py (not upstream README.md!)
    diff_files = run_git(wt, "diff", "--name-only", f"{updated.base_sha}..{updated.head_sha}").stdout.splitlines()
    assert diff_files == ["src/alpha.py"]

    # Now create a conflicting commit on main over src/alpha.py and verify safe abort
    (repo / "src" / "alpha.py").write_text("def alpha(x):\n    return x + 99\n", encoding="utf-8")
    run_git(repo, "add", "src/alpha.py")
    run_git(repo, "commit", "-m", "conflicting alpha change")
    conflict_res = rebase_ticket(store, cfg, onto_ref="main", fetch=False)
    assert conflict_res["ok"] is False
    assert "src/alpha.py" in conflict_res["conflicts"]
    # Worktree was cleanly aborted (not stuck in rebase) and state.base_sha unchanged
    assert store.read().base_sha == new_main
    assert not (wt / ".git" / "rebase-merge").exists()


def test_antigravity_native_hook_and_unspoofable_role_leases(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    repo = _init_repo(tmp_path)
    store, _ = _pass_prereqs_through_scope(
        repo,
        "GH-303",
        {"hits": [], "fix_plan": [{"file": "src/alpha.py", "line": 2, "sha": current_head(repo), "change": "x"}]},
    )
    capsys.readouterr()

    # 1) Antigravity PreToolUse allow MUST emit {"decision": "allow"} (never {})
    agy_allow_payload = {
        "hookEventName": "PreToolUse",
        "conversationId": "conv-main",
        "cwd": str(repo),
        "toolCall": {"name": "run_command", "args": {"CommandLine": "fixctl next GH-303"}},
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(agy_allow_payload)))
    assert run_hook_from_stdin() == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"decision": "allow"}
    # Running `fixctl next GH-303` automatically bound main's conversationId to state.run.id
    bound_run = store.read().run
    assert bound_run is not None and bound_run["id"] == "conv-main"

    # Issue a pending review file on GH-303
    with store.transaction() as st:
        st.reviews.append(
            ReviewIssue(
                id="R1-attack",
                kind="attack",
                round=1,
                head="deadbeef",
                file="review-R1-attack.json",
                issued_at=utc_now(),
            )
        )
    rev_path = str(store.path("review-R1-attack.json"))

    # 2) `main` (`conv-main`) is STRICTLY DENIED from writing review-R1-attack.json even with a lease!
    lease = issue_role_lease(store, "reviewer", target_file="review-R1-attack.json")
    assert len(list_role_leases(store)) == 1
    agy_main_write = {
        "hookEventName": "PreToolUse",
        "conversationId": "conv-main",
        "cwd": str(repo),
        "toolCall": {"name": "write_file", "args": {"Path": rev_path}},
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(agy_main_write)))
    assert run_hook_from_stdin() == 0
    denied = json.loads(capsys.readouterr().out)
    assert denied["decision"] == "deny"
    assert "independent reviewer" in denied["reason"]

    # 3) Independent Antigravity subagent (`conv-reviewer-1 != conv-main`) IS ALLOWED!
    agy_sub_write = {
        "hookEventName": "PreToolUse",
        "conversationId": "conv-reviewer-1",
        "cwd": str(repo),
        "toolCall": {"name": "write_file", "args": {"Path": rev_path}},
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(agy_sub_write)))
    assert run_hook_from_stdin() == 0
    allowed = json.loads(capsys.readouterr().out)
    assert allowed == {"decision": "allow"}

    # 4) Missing session_id stays fail-closed (DENY)
    code_anon, _ = handle_hook_event(
        {"hook_event_name": "PreToolUse", "tool_name": "write_file", "tool_input": {"Path": rev_path}},
        repo_root=repo,
    )
    assert code_anon == 2

    # 5) Antigravity Stop returns {"decision": "continue"} when fullyIdle=true,
    #    and {"decision": ""} when fullyIdle=false (background subagents still running)
    agy_stop_busy = {"hookEventName": "Stop", "conversationId": "conv-main", "cwd": str(repo), "fullyIdle": False}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(agy_stop_busy)))
    assert run_hook_from_stdin() == 0
    assert json.loads(capsys.readouterr().out) == {"decision": ""}

    agy_stop = {"hookEventName": "Stop", "conversationId": "conv-main", "cwd": str(repo), "fullyIdle": True}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(agy_stop)))
    assert run_hook_from_stdin() == 0
    stop_out = json.loads(capsys.readouterr().out)
    assert stop_out["decision"] == "continue"
    assert revoke_role_lease(store, lease["id"]) is True

    # 6) setup_runtime("antigravity") installs proper named-hook schema invoking `fixctl hook`
    res = setup_runtime("antigravity", tmp_path / "agy_proj", scope="project")
    hooks_cfg = json.loads(Path(res["hooks"]).read_text(encoding="utf-8"))
    assert "fixctl" in hooks_cfg
    assert hooks_cfg["fixctl"]["PreToolUse"][0]["hooks"][0]["command"] == "fixctl hook"
    assert hooks_cfg["fixctl"]["Stop"][0]["command"] == "fixctl hook"


def test_detect_remote_user_and_intake_duplicate_pr_guard(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    run_git(repo, "remote", "add", "origin", "https://xiudongy@github.com/nevertoday/demo.git")
    assert detect_remote_user(repo) == "xiudongy"
    run_git(repo, "remote", "set-url", "origin", "https://x-access-token@github.com/nevertoday/demo.git")
    assert detect_remote_user(repo) == ""

    # Duplicate PR check during intake with --fail-on-duplicate-pr
    (repo / ".fixctl.toml").write_text(
        'version = 1\n\n[project]\nname = "demo"\ndefault_branch = "main"\n\n'
        '[tracker]\nprovider = "local"\n\n[forge]\nprovider = "github"\nrepo = "org/demo"\n',
        encoding="utf-8",
    )
    fake_dups = [{"number": 438, "url": "https://github.com/org/demo/pull/438", "title": "dup", "branch": "fix/gh-436"}]
    with patch("fixctl.adapters.tracker.GitHubForge.find_duplicate_prs", return_value=fake_dups):
        rc_fail = cli_main(
            [
                "--repo",
                str(repo),
                "intake",
                "GH-436",
                "--title",
                "Test dup",
                "--fail-on-duplicate-pr",
            ]
        )
        assert rc_fail == 1

        rc_warn = cli_main(["--repo", str(repo), "intake", "GH-436", "--title", "Test dup"])
        assert rc_warn == 0
        pf = json.loads((repo / ".fixctl" / "tickets" / "GH-436" / "preflight.json").read_text(encoding="utf-8"))
        assert pf["duplicate_prs"] == fake_dups


def test_verifier_skips_test_overlay_on_test_only_fix(tmp_path: Path) -> None:
    from fixctl.adapters.verifier import _overlay_new_tests
    from fixctl.core.evidence import overlay_inputs
    from fixctl.core.state import TicketState

    repo = _init_repo(tmp_path)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_clock.py").write_text("assert False\n", encoding="utf-8")
    run_git(repo, "add", "tests/test_clock.py")
    run_git(repo, "commit", "-m", "add flaky test")
    base_sha = current_head(repo)

    # Fix ONLY the test file (pure test-only fix)
    (repo / "tests" / "test_clock.py").write_text("assert True\n", encoding="utf-8")
    run_git(repo, "add", "tests/test_clock.py")
    run_git(repo, "commit", "-m", "fix flaky test")
    head_sha = current_head(repo)

    base_wt = tmp_path / "base-wt"
    run_git(repo, "worktree", "add", "--detach", str(base_wt), base_sha)
    try:
        cfg = FixctlConfig(repo_root=repo)
        state = TicketState("GH-1", worktree=str(repo), base_sha=base_sha, head_sha=head_sha)
        overlaid = _overlay_new_tests(base_wt, overlay_inputs(cfg, state))
        assert overlaid == []
        assert (base_wt / "tests" / "test_clock.py").read_text(encoding="utf-8") == "assert False\n"
    finally:
        run_git(repo, "worktree", "remove", "--force", str(base_wt))

