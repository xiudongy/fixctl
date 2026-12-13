"""Tests for 3-Role Adaptive Kernel: independent reproducer, warm builder, prod-only risk scan, and pre-review verify."""

from __future__ import annotations

import stat
from pathlib import Path

from fixctl.adapters.runtime import setup_runtime
from fixctl.cli import main as cli_main
from fixctl.core.config import FixctlConfig, GovernanceConfig, VerifierConfig, load_config
from fixctl.core.engine import compute_next, run_done_gate, steps_for_state
from fixctl.core.gates import _scope_hits_risk_signal, plan_review_required, required_review_kinds
from fixctl.core.git_ops import current_head, run_git
from fixctl.core.hook import handle_hook_event
from fixctl.core.models import GovernanceProfile, ReviewKind, Step
from fixctl.core.state import TicketStore


def _init_adaptive_repo(tmp_path: Path, *, profile: str = "adaptive", verifier_mode: str = "worktree") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    run_git(repo, "init", "-b", "main")
    run_git(repo, "config", "user.email", "test@example.com")
    run_git(repo, "config", "user.name", "Test")

    (repo / "app").mkdir()
    (repo / "app" / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text(
        "from app.calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    (repo / ".fixctl.toml").write_text(
        "version = 1\n\n"
        "[project]\n"
        'name = "demo"\n'
        'default_branch = "main"\n\n'
        "[tracker]\n"
        'provider = "local"\n\n'
        "[forge]\n"
        'provider = "local"\n\n'
        "[governance]\n"
        f'profile = "{profile}"\n'
        "agent_seals = false\n"
        "drift_check = false\n\n"
        "[verifier]\n"
        f'mode = "{verifier_mode}"\n\n'
        "[[packages]]\n"
        'name = "root"\n'
        'path = "."\n'
        'test_cmd = "python3 -c \'import app.calc; assert app.calc.add(2, 3) == 5\'"\n',
        encoding="utf-8",
    )
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "initial")
    return repo


def _write_repro_script(store: TicketStore) -> None:
    repro_dir = store.path("repro")
    repro_dir.mkdir(parents=True, exist_ok=True)
    script = repro_dir / "run.sh"
    script.write_text(
        "#!/usr/bin/env sh\n"
        "python3 -c 'import app.calc; assert app.calc.add(2, 3) == 5' >/dev/null 2>&1\n"
        "if [ $? -eq 0 ]; then\n"
        '  echo \'{"ac":"AC-1","status":"pass","level":"unit"}\' >> "$FIXCTL_AC_LOG"\n'
        "  exit 0\n"
        "else\n"
        '  echo \'{"ac":"AC-1","status":"fail","level":"unit"}\' >> "$FIXCTL_AC_LOG"\n'
        "  exit 1\n"
        "fi\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


def test_adaptive_profile_effective_flags_and_ephemeral_mode(tmp_path: Path) -> None:
    repo_wt = _init_adaptive_repo(tmp_path / "wt", profile="adaptive", verifier_mode="worktree")
    cfg_wt = load_config(repo_wt)
    assert cfg_wt.governance.profile == GovernanceProfile.ADAPTIVE
    assert cfg_wt.effective_builder_mode is True
    assert cfg_wt.effective_combine_diagnose_scope is True
    assert cfg_wt.effective_risk_gated_plan_review is True
    assert cfg_wt.effective_require_verify_tests is True
    assert cfg_wt.effective_verify_before_review is True

    # Ephemeral container verifiers default to post-review verify even under adaptive profile
    repo_eph = _init_adaptive_repo(tmp_path / "eph", profile="adaptive", verifier_mode="ephemeral")
    cfg_eph = load_config(repo_eph)
    assert cfg_eph.effective_builder_mode is True
    assert cfg_eph.effective_require_verify_tests is True
    assert cfg_eph.effective_verify_before_review is False

    # Standard profile remains backwards-compatible by default
    repo_std = _init_adaptive_repo(tmp_path / "std", profile="standard", verifier_mode="worktree")
    cfg_std = load_config(repo_std)
    assert cfg_std.effective_builder_mode is False
    assert cfg_std.effective_risk_gated_plan_review is False
    assert cfg_std.effective_verify_before_review is False

    # Strict profile forces non-builder and full gates
    cfg_strict = FixctlConfig(
        repo_root=repo_std,
        governance=GovernanceConfig(profile=GovernanceProfile.STRICT, builder_mode=True),
        verifier=VerifierConfig(mode="worktree"),
    )
    assert cfg_strict.effective_builder_mode is False
    assert cfg_strict.effective_require_verify_tests is True


def test_scope_risk_signal_ignores_test_files_but_catches_prod_files(tmp_path: Path) -> None:
    repo = _init_adaptive_repo(tmp_path, profile="adaptive")
    cfg = load_config(repo)
    assert cli_main(["--repo", str(repo), "intake", "GH-501", "--title", "Flaky clock test"]) == 0
    store = TicketStore("GH-501", cfg.tickets_root)
    state = store.read()

    # Test-only scope mentioning utc/token/fetch/status must NOT trigger P1-plan false positive
    test_only_scope = {
        "fix_plan": [
            {
                "file": "tests/test_calc.py",
                "line": 1,
                "sha": state.base_sha,
                "change": "pin utc clock and verify fetch( status token handling in test fixture",
            }
        ],
        "hits": [{"file": "tests/test_calc.py", "line": 1, "label": "same", "action": "fix_here"}],
    }
    store.write_json("scope.json", test_only_scope)
    assert _scope_hits_risk_signal(test_only_scope, cfg) is False
    assert plan_review_required(cfg, state, store) is False

    # Production file with risk pattern DOES trigger P1-plan
    prod_risk_scope = {
        "fix_plan": [
            {
                "file": "app/calc.py",
                "line": 1,
                "sha": state.base_sha,
                "change": "update auth token check in production handler",
            }
        ],
        "hits": [{"file": "app/calc.py", "line": 1, "label": "same", "action": "fix_here"}],
    }
    store.write_json("scope.json", prod_risk_scope)
    assert _scope_hits_risk_signal(prod_risk_scope, cfg) is True
    assert plan_review_required(cfg, state, store) is True


def test_three_role_adaptive_e2e_hook_gate_verify_first_and_escalation(tmp_path: Path) -> None:
    repo = _init_adaptive_repo(tmp_path, profile="adaptive", verifier_mode="worktree")
    cfg = load_config(repo)
    assert cli_main(["--repo", str(repo), "intake", "GH-502", "--title", "add subtracts instead of adding"]) == 0
    store = TicketStore("GH-502", cfg.tickets_root)
    state = store.read()
    wt = Path(state.worktree)

    # 1. Step 1 is ALWAYS independent `reproducer` (never `builder`)
    n_repro = compute_next(store, cfg)
    assert n_repro.step == Step.REPRO
    assert n_repro.actor == "reproducer"

    # Hook gate before repro: production file edit is BLOCKED, test file edit is ALLOWED
    code_prod_pre, msg_prod_pre = handle_hook_event(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "edit_file",
            "tool_input": {"Path": str(wt / "app" / "calc.py")},
        },
        repo_root=repo,
    )
    assert code_prod_pre == 2 and "repro" in msg_prod_pre
    code_test_pre, _ = handle_hook_event(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "edit_file",
            "tool_input": {"Path": str(wt / "tests" / "test_calc.py")},
        },
        repo_root=repo,
    )
    assert code_test_pre == 0

    # Complete independent repro (base RED + freeze ac.json)
    store.write_json(
        "ac.json",
        {
            "items": [
                {
                    "id": "AC-1",
                    "kind": "defect",
                    "level": "unit",
                    "description": "add(2, 3) must return 5",
                }
            ]
        },
    )
    _write_repro_script(store)
    assert cli_main(["--repo", str(repo), "verify", "GH-502", "--side", "base"]) == 0
    assert cli_main(["--repo", str(repo), "done", "GH-502", "repro"]) == 0

    # 2. After repro passes: next dispatches Warm `builder` (`diagnose -> scope -> direct fix`)
    n_build = compute_next(store, cfg)
    assert n_build.step == Step.DIAGNOSE
    assert n_build.actor == "builder"
    assert n_build.action == "build_pipeline"
    assert "fixctl-builder" in n_build.agent_line

    # Hook gate between repro and scope: BOTH prod AND test edits in worktree are BLOCKED!
    for rel in ("app/calc.py", "tests/test_calc.py"):
        code_mid, msg_mid = handle_hook_event(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "edit_file",
                "tool_input": {"Path": str(wt / rel)},
            },
            repo_root=repo,
        )
        assert code_mid == 2 and "prerequisite gate" in msg_mid

    # Builder writes diagnosis.json + scope.json (low-risk T1 -> skips P1-plan)
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": state.base_sha,
            "first_wrong_decision": {
                "file": "app/calc.py",
                "line": 2,
                "sha": state.base_sha,
                "why": "subtracts b instead of adding",
            },
            "affected_acs": ["AC-1"],
            "evidence": [f"app/calc.py:2@{state.base_sha}"],
            "hypotheses_refuted": ["not a test bug"],
            "premise_check": {"elimination_viable": False},
        },
    )
    assert cli_main(["--repo", str(repo), "done", "GH-502", "diagnose"]) == 0

    store.write_json(
        "scope.json",
        {
            "fix_plan": [
                {
                    "file": "app/calc.py",
                    "line": 2,
                    "sha": state.base_sha,
                    "change": "return a + b",
                }
            ],
            "hits": [{"file": "app/calc.py", "line": 2, "label": "same", "action": "fix_here"}],
        },
    )
    assert cli_main(["--repo", str(repo), "done", "GH-502", "scope"]) == 0

    # Hook gate IMMEDIATELY unlocks worktree edits once `done scope` passes!
    code_unlocked, _ = handle_hook_event(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "edit_file",
            "tool_input": {"Path": str(wt / "app" / "calc.py")},
        },
        repo_root=repo,
    )
    assert code_unlocked == 0

    # 3. Simulate a broken fix commit first to verify pre-review VERIFY fails fast & reopens FIX
    (wt / "app" / "calc.py").write_text("def add(a, b):\n    return a * b\n", encoding="utf-8")
    run_git(wt, "add", "app/calc.py")
    run_git(wt, "commit", "-m", "bad fix attempt")
    bad_head = current_head(wt)
    assert cli_main(["--repo", str(repo), "risk", "GH-502"]) == 0
    store.write_json("related.json", {"head_sha": bad_head, "passed": True, "new_failures": []})
    store.write_json("test-quality.json", {"head_sha": bad_head, "passed": True, "findings": []})
    assert cli_main(["--repo", str(repo), "done", "GH-502", "fix"]) == 0

    # Under adaptive + worktree, VERIFY runs BEFORE REVIEW!
    assert steps_for_state(store.read(), cfg) == (
        Step.INTAKE,
        Step.REPRO,
        Step.DIAGNOSE,
        Step.SCOPE,
        Step.FIX,
        Step.VERIFY,
        Step.REVIEW,
        Step.PUBLISH,
    )
    n_ver = compute_next(store, cfg)
    assert n_ver.step == Step.VERIFY

    # Running verify on broken head fails and automatically reopens FIX (never wasting LLM review!)
    assert cli_main(["--repo", str(repo), "verify", "GH-502"]) == 1
    n_rework = compute_next(store, cfg)
    assert n_rework.step == Step.FIX
    assert n_rework.action == "rework_fix"
    assert n_rework.session == "fresh"
    assert "pre-review verify failure" in n_rework.brief

    # 4. Commit the real fix -> VERIFY passes -> REVIEW runs single `combined` blind pass with verify evidence
    (wt / "app" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    run_git(wt, "add", "app/calc.py")
    run_git(wt, "commit", "-m", "fix add operator")
    good_head = current_head(wt)
    assert cli_main(["--repo", str(repo), "risk", "GH-502"]) == 0
    store.write_json("related.json", {"head_sha": good_head, "passed": True, "new_failures": []})
    store.write_json("test-quality.json", {"head_sha": good_head, "passed": True, "findings": []})
    assert cli_main(["--repo", str(repo), "done", "GH-502", "fix"]) == 0

    assert cli_main(["--repo", str(repo), "verify", "GH-502"]) == 0

    n_rev = compute_next(store, cfg)
    assert n_rev.step == Step.REVIEW
    assert n_rev.review_id == "R1-combined"
    assert n_rev.parallel_tasks == ()
    rpack_md = store.path("context-pack-R1.md").read_text(encoding="utf-8")
    assert "Deterministic Base-vs-Fix Verification" in rpack_md
    assert "AC-1" in rpack_md

    # 5. If R1-combined requests rework -> review escalates to split `ATTACK + TESTS` on next round!
    store.write_json(
        "review-R1-combined.json",
        {
            "review_id": "R1-combined",
            "kind": "combined",
            "head": good_head,
            "verdict": "changes_requested",
            "findings": [{"id": "F1", "severity": "medium", "title": "Add edge test", "detail": "Cover negatives"}],
        },
    )
    store.write_json("dispositions-1.json", {"items": [{"finding": "F1", "action": "fix", "evidence": "will add"}]})
    out_rev = run_done_gate(store, Step.REVIEW, cfg)
    assert out_rev.passed is False
    assert out_rev.next_action == "rework_fix"
    assert store.read().facts.get("review_escalated") is True
    assert required_review_kinds(cfg, store.read()) == (ReviewKind.ATTACK, ReviewKind.TESTS)


def test_subagent_stop_seals_builder_commits_and_setup_installs_builder_role(tmp_path: Path) -> None:
    repo = _init_adaptive_repo(tmp_path, profile="adaptive")
    cfg = load_config(repo)
    assert cli_main(["--repo", str(repo), "intake", "GH-503", "--title", "Seal test"]) == 0
    store = TicketStore("GH-503", cfg.tickets_root)
    wt = Path(store.read().worktree)
    (wt / "app" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    run_git(wt, "add", "app/calc.py")
    run_git(wt, "commit", "-m", "builder commit")
    head = current_head(wt)

    code, _ = handle_hook_event(
        {
            "hook_event_name": "SubagentStop",
            "agent_type": "fixctl-builder",
            "agent_id": "builder-1",
            "brief": f"ticket GH-503; ticket dir {store.dir}",
        },
        repo_root=repo,
    )
    assert code == 0
    seals = store.read().seals.get("heads") or []
    assert any(s.get("sha") == head and s.get("agent") == "builder-1" for s in seals)

    # Claude setup installs fixctl-builder.md role file
    res = setup_runtime("claude", tmp_path / "claude_proj", scope="project")
    assert any(p.endswith("fixctl-builder.md") for p in res["agents"])
