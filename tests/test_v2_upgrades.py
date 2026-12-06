"""Comprehensive regression tests for fixctl v2 upgrades (Phase 0, Phase 1, Phase 2)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from fixctl.cli import main
from fixctl.core.config import load_config
from fixctl.core.context_pack import build_context_pack, match_domain_checklists
from fixctl.core.engine import compute_next
from fixctl.core.harvest import collect_harvest, promote_checklists
from fixctl.core.hook import handle_hook_event
from fixctl.core.scan import run_pattern_scan
from fixctl.core.scorecard import build_scorecard
from fixctl.core.state import TicketStore
from fixctl.core.test_quality import run_test_quality
from tests.conftest import git


def _prepare_repro_passed(repo: Path, ticket: str) -> tuple[TicketStore, str]:
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", ticket, "--offline", "--title", f"Ticket {ticket}"]) == 0
    cfg = load_config(repo)
    store = TicketStore(ticket, cfg.tickets_root)
    base_sha = store.read().base_sha
    store.write_json(
        "ac.json",
        {
            "items": [
                {"id": "AC-1", "kind": "defect", "level": "unit", "description": "clamp discount"},
            ]
        },
    )
    store.path("repro").mkdir(parents=True, exist_ok=True)
    store.path("repro/run.sh").write_text(
        "#!/usr/bin/env bash\n"
        "if python3 -c 'from src.calc import apply_discount; assert apply_discount(100, 150) == 0'; then\n"
        '  echo \'{"ac":"AC-1","status":"pass","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        "  exit 0\n"
        "else\n"
        '  echo \'{"ac":"AC-1","status":"fail","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        "  exit 1\n"
        "fi\n",
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "verify", ticket, "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", ticket, "repro"]) == 0
    return store, base_sha


def test_scan_works_inside_dot_fixctl_worktree(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert (
        main(["--repo", str(repo), "intake", "GH-701", "--offline", "--title", "Scan inside worktree"]) == 0
    )
    cfg = load_config(repo)
    st = TicketStore("GH-701", cfg.tickets_root).read()
    wt = Path(st.worktree)
    assert ".fixctl" in wt.parts

    res = run_pattern_scan(wt, st.base_sha, [r"def add_discount"])
    assert res["total_hits"] >= 1, "rg must not exclude the ticket worktree living under .fixctl/worktrees/"
    assert any(h["file"] == "src/calc.py" for h in res["patterns"][0]["hits"])


def test_subagent_stop_antigravity_transcript_and_fallback_seals(
    python_bug_repo: Path, tmp_path: Path
) -> None:
    repo = python_bug_repo
    store, _ = _prepare_repro_passed(repo, "GH-702")
    st = store.read()
    wt = Path(st.worktree)

    # Fixer commit in worktree
    (wt / "src/calc.py").write_text(
        "def apply_discount(price: float, percent: float) -> float:\n"
        "    clamped = max(0.0, min(100.0, percent))\n"
        "    return price * (1.0 - clamped / 100.0)\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "fix: clamp discount")

    # Simulate Antigravity transcript format (`source: "USER"`, `type: "USER_INPUT"`)
    fixer_transcript = tmp_path / "fixer-transcript.jsonl"
    fixer_transcript.write_text(
        json.dumps(
            {
                "source": "USER",
                "type": "USER_INPUT",
                "content": f"ticket GH-702; ticket dir {store.dir}; worktree {wt}",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    code, _ = handle_hook_event(
        {
            "hook_event_name": "SubagentStop",
            "type_name": "fixctl-fixer",
            "conversation_id": "conv-fixer-1",
            "transcript_path": str(fixer_transcript),
        },
        repo_root=repo,
    )
    assert code == 0
    st_after_fix = store.read()
    assert len(st_after_fix.seals["heads"]) == 1
    assert st_after_fix.seals["heads"][0]["agent"] == "conv-fixer-1"

    # Simulate reviewer finishing with direct `prompt` field (Antigravity/Codex style)
    store.write_json(
        "review-R1-attack.json",
        {
            "review_id": "R1-attack",
            "kind": "attack",
            "head": st_after_fix.seals["heads"][0]["sha"],
            "verdict": "approve",
            "findings": [],
        },
    )
    code2, _ = handle_hook_event(
        {
            "hook_event_name": "SubagentStop",
            "subagent_type": "fixctl-reviewer",
            "conversation_id": "conv-rev-1",
            "prompt": f"ticket GH-702; ticket dir {store.dir}; write {store.path('review-R1-attack.json')}",
        },
        repo_root=repo,
    )
    assert code2 == 0
    assert "review-R1-attack.json" in store.read().seals["files"]


def test_worktree_setup_cmd_runs_on_intake_and_verify(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    cfg_path = repo / ".fixctl.toml"
    text = cfg_path.read_text(encoding="utf-8")
    text = text.replace(
        'worktree_dir = ".fixctl/worktrees"',
        'worktree_dir = ".fixctl/worktrees"\nworktree_setup_cmd = "echo prepared > .worktree-ready"',
    )
    cfg_path.write_text(text, encoding="utf-8")
    (repo / ".gitignore").write_text(".fixctl/\n.worktree-ready\n", encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-m", "chore: ignore marker")

    assert main(["--repo", str(repo), "intake", "GH-703", "--offline", "--title", "Setup hook"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-703", cfg.tickets_root)
    wt = Path(store.read().worktree)
    assert (wt / ".worktree-ready").read_text(encoding="utf-8").strip() == "prepared"
    assert store.read_json("preflight.json")["worktree_setup_ran"] is True


def test_drift_check_and_publish_blocks_stale_base(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    store, base_sha = _prepare_repro_passed(repo, "GH-704")
    # Configure local forge/tracker so publish executes locally
    cfg_path = repo / ".fixctl.toml"
    cfg_txt = cfg_path.read_text(encoding="utf-8")
    cfg_txt = cfg_txt.replace('provider = "github"', 'provider = "local"')
    cfg_path.write_text(cfg_txt, encoding="utf-8")

    # Diagnose + scope (lean T1 to move swiftly through gates)
    cfg_txt = cfg_path.read_text(encoding="utf-8").replace('profile = "standard"', 'profile = "lean"')
    cfg_path.write_text(cfg_txt, encoding="utf-8")

    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {
                "file": "src/calc.py",
                "line": 3,
                "sha": base_sha,
                "why": "missing clamp",
            },
            "affected_acs": ["AC-1"],
            "evidence": ["src/calc.py:3"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-704", "diagnose"]) == 0
    store.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp"}]},
    )
    assert main(["--repo", str(repo), "done", "GH-704", "scope"]) == 0

    wt = Path(store.read().worktree)
    (wt / "src/calc.py").write_text(
        "def apply_discount(price: float, percent: float) -> float:\n"
        "    clamped = max(0.0, min(100.0, percent))\n"
        "    return price * (1.0 - clamped / 100.0)\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "fix: clamp")
    assert main(["--repo", str(repo), "risk", "GH-704"]) == 0
    assert main(["--repo", str(repo), "related", "GH-704"]) == 0
    assert main(["--repo", str(repo), "done", "GH-704", "fix"]) == 0

    head = store.read().head_sha
    assert main(["--repo", str(repo), "next", "GH-704"]) == 0
    store.write_json(
        "review-R1-attack.json",
        {"review_id": "R1-attack", "kind": "attack", "head": head, "verdict": "approve", "findings": []},
    )
    store.write_json(
        "review-R1-tests.json",
        {"review_id": "R1-tests", "kind": "tests", "head": head, "verdict": "approve", "findings": []},
    )
    assert main(["--repo", str(repo), "done", "GH-704", "review"]) == 0
    assert main(["--repo", str(repo), "verify", "GH-704"]) == 0

    # Now advance `main` on the same file `src/calc.py`!
    (repo / "src/calc.py").write_text(
        "def apply_discount(price: float, percent: float) -> float:\n"
        "    # refactored on main\n"
        "    return max(0.0, price * (1.0 - percent / 100.0))\n",
        encoding="utf-8",
    )
    git(repo, "add", "src/calc.py")
    git(repo, "commit", "-m", "refactor: upstream discount rewrite")

    # `fixctl drift` detects overlap
    assert main(["--repo", str(repo), "drift", "GH-704"]) == 1
    drift = store.read_json("drift.json")
    assert drift["drifted"] is True
    assert "src/calc.py" in drift["overlapping_files"]

    # `fixctl publish` refuses stale publish and sets StopReason.STALE_BASE
    assert main(["--repo", str(repo), "publish", "GH-704"]) == 1
    st_pub = store.read()
    assert st_pub.stopped is not None
    assert st_pub.stopped["reason"] == "stale_base"


def test_l0_architecture_choice_requires_evidence_and_stops_for_human(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    store, base_sha = _prepare_repro_passed(repo, "GH-705")

    # Missing existing_alternative must fail diagnose gate (prevents noisy speculative rewrites)
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["repro"],
            "premise_check": {
                "checked": True,
                "elimination_viable": True,
                "option_a_local": "clamp",
                "option_b_architectural": "rewrite",
            },
        },
    )
    assert main(["--repo", str(repo), "done", "GH-705", "diagnose"]) == 1

    # With concrete existing_alternative -> passes diagnose AND stops with architecture_choice
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["repro"],
            "premise_check": {
                "checked": True,
                "elimination_viable": True,
                "existing_alternative": "src/calc.py:1@base already has helper",
                "option_a_local": "clamp locally",
                "option_b_architectural": "remove redundant discount layer",
            },
        },
    )
    assert main(["--repo", str(repo), "done", "GH-705", "diagnose"]) == 0
    st = store.read()
    assert st.stopped is not None
    assert st.stopped["reason"] == "architecture_choice"
    assert st.facts.get("l0_elimination_triggered") is True

    # Human records choice and resumes cleanly
    assert (
        main(
            [
                "--repo",
                str(repo),
                "accept",
                "GH-705",
                "architecture",
                "--author",
                "alice",
                "--reason",
                "option_b: eliminate redundant layer",
            ]
        )
        == 0
    )
    assert main(["--repo", str(repo), "resume", "GH-705"]) == 0
    assert store.read().stopped is None


def test_parallel_reviews_smart_delta_pack_and_models_routing(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    store, base_sha = _prepare_repro_passed(repo, "GH-706")
    # Configure custom `[models]` routing in .fixctl.toml
    cfg_path = repo / ".fixctl.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8")
        + '\n[models]\nreviewer = "fixctl-reviewer model=pro effort=high"\n'
        + 'delta_reviewer = "fixctl-reviewer model=flash effort=low"\n',
        encoding="utf-8",
    )

    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["repro"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-706", "diagnose"]) == 0
    store.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp"}]},
    )
    # Trigger plan review and approve
    assert main(["--repo", str(repo), "done", "GH-706", "scope"]) == 1
    assert main(["--repo", str(repo), "next", "GH-706"]) == 0
    store.write_json(
        "review-P1-plan.json", {"review_id": "P1-plan", "kind": "plan", "verdict": "approve", "findings": []}
    )
    assert main(["--repo", str(repo), "done", "GH-706", "scope"]) == 0

    cfg = load_config(repo)
    # Fixer next step generates context-pack-fix.md
    instr_fix = compute_next(store, cfg)
    assert instr_fix.step is not None and instr_fix.step.value == "fix"
    assert "context-pack-fix.md" in instr_fix.brief
    assert store.path("context-pack-fix.md").is_file()

    # Commit fix
    wt = Path(store.read().worktree)
    (wt / "src/calc.py").write_text(
        "def apply_discount(price: float, percent: float) -> float:\n"
        "    clamped = max(0.0, min(100.0, percent))\n"
        "    return price * (1.0 - clamped / 100.0)\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "fix: clamp")
    assert main(["--repo", str(repo), "risk", "GH-706"]) == 0
    assert main(["--repo", str(repo), "related", "GH-706"]) == 0
    assert main(["--repo", str(repo), "done", "GH-706", "fix"]) == 0

    # Round 1 review: emits PARALLEL TASKS for both attack and tests with full reviewer model
    instr_r1 = compute_next(store, cfg)
    assert len(instr_r1.parallel_tasks) == 2
    assert {t["kind"] for t in instr_r1.parallel_tasks} == {"attack", "tests"}
    assert "PARALLEL TASKS (2):" in instr_r1.format_text()
    assert instr_r1.agent_line == "fixctl-reviewer model=pro effort=high"
    assert store.path("context-pack-R1.md").is_file()

    # Request rework in R1, commit narrow change on same file -> Round 2 uses delta mode + delta_reviewer model!
    h1 = store.read().head_sha
    store.write_json(
        "review-R1-attack.json",
        {
            "review_id": "R1-attack",
            "kind": "attack",
            "head": h1,
            "verdict": "changes_requested",
            "findings": [
                {"id": "A1", "severity": "medium", "file": "src/calc.py", "title": "handle negative price"}
            ],
        },
    )
    store.write_json(
        "review-R1-tests.json",
        {"review_id": "R1-tests", "kind": "tests", "head": h1, "verdict": "approve", "findings": []},
    )
    store.write_json(
        "dispositions-1.json", {"items": [{"finding": "A1", "action": "fix", "evidence": "fixing"}]}
    )
    assert main(["--repo", str(repo), "done", "GH-706", "review"]) == 1

    (wt / "src/calc.py").write_text(
        "def apply_discount(price: float, percent: float) -> float:\n"
        "    clamped = max(0.0, min(100.0, percent))\n"
        "    return max(0.0, price) * (1.0 - clamped / 100.0)\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "fix: guard negative price")
    assert main(["--repo", str(repo), "risk", "GH-706"]) == 0
    assert main(["--repo", str(repo), "related", "GH-706"]) == 0
    assert main(["--repo", str(repo), "done", "GH-706", "fix"]) == 0

    instr_r2 = compute_next(store, cfg)
    assert "mode delta" in instr_r2.brief
    assert instr_r2.agent_line == "fixctl-reviewer model=flash effort=low"

    # Harvest + promote checklists + verify blind reviewer pack excludes checklists while fix pack includes them
    collect_harvest(store)
    promoted = promote_checklists(store, cfg.checklists_root)
    assert len(promoted) == 1
    assert match_domain_checklists(cfg.checklists_root, ["src/calc.py"])
    fix_pack = build_context_pack(
        store, store.read(), cfg, out_md="p-fix.md", out_json="p-fix.json", include_blind_safe_only=False
    )
    blind_pack = build_context_pack(
        store, store.read(), cfg, out_md="p-blind.md", out_json="p-blind.json", include_blind_safe_only=True
    )
    assert "Matched Domain Checklists" in Path(fix_pack["markdown_file"]).read_text(encoding="utf-8")
    assert "Matched Domain Checklists" not in Path(blind_pack["markdown_file"]).read_text(encoding="utf-8")

    # Scorecard exposes v2 telemetry
    sc = build_scorecard(store)
    assert "first_round_pass" in sc
    assert "l0_elimination_triggered" in sc
    assert "seals_files_count" in sc


def test_verify_tests_kills_mutants_and_catches_tautology_and_survived_mutant(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    store, _ = _prepare_repro_passed(repo, "GH-707")
    cfg = load_config(repo)
    wt = Path(store.read().worktree)

    # 1. Real fix + real test -> passes base fast-fail AND kills the production hunk mutant!
    (wt / "src/calc.py").write_text(
        "def apply_discount(price: float, percent: float) -> float:\n"
        "    clamped = max(0.0, min(100.0, percent))\n"
        "    return price * (1.0 - clamped / 100.0)\n",
        encoding="utf-8",
    )
    (wt / "tests/test_calc.py").write_text(
        "from src.calc import apply_discount\n\n"
        "def test_normal_discount() -> None:\n"
        "    assert apply_discount(100, 20) == 80\n\n"
        "def test_over_100_percent_clamps_to_zero() -> None:\n"
        "    assert apply_discount(100, 150) == 0\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py", "tests/test_calc.py")
    git(wt, "commit", "-m", "fix: clamp + real regression test")

    with store.transaction() as st:
        st.head_sha = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()

    res_good = run_test_quality(store, store.read(), cfg)
    assert res_good["passed"] is True
    assert res_good["base"]["failed_fast"] is True
    assert res_good["mutation"]["ran"] is True
    assert res_good["mutation"]["killed"] >= 1
    assert res_good["mutation"]["survived"] == []

    # 2. Add an untested dead helper in another file -> hunk mutation check MUST flag SURVIVED_MUTANT!
    (wt / "src/extra.py").write_text(
        "def unused_helper(x: int) -> int:\n    return x + 1\n", encoding="utf-8"
    )
    git(wt, "add", "src/extra.py")
    git(wt, "commit", "-m", "chore: untested extra prod hunk")
    with store.transaction() as st:
        st.head_sha = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()

    res_survived = run_test_quality(store, store.read(), cfg)
    assert res_survived["passed"] is False
    assert any(f["code"] == "SURVIVED_MUTANT" for f in res_survived["findings"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary required for JS global leak guard test")
def test_verify_tests_catches_js_global_leak(tmp_path: Path) -> None:
    repo = tmp_path / "jsrepo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "src").mkdir()
    (repo / "test").mkdir()
    (repo / "src/add.mjs").write_text("export function add(a, b) { return a - b; }\n", encoding="utf-8")
    (repo / "test/add.test.mjs").write_text(
        'import assert from "node:assert/strict";\nimport { it } from "node:test";\n'
        'import { add } from "../src/add.mjs";\n'
        'it("baseline", () => { assert.equal(typeof add, "function"); });\n',
        encoding="utf-8",
    )
    git(repo, "add", "src/add.mjs", "test/add.test.mjs")
    git(repo, "commit", "-m", "init")

    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-708", "--offline", "--title", "JS leak test"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-708", cfg.tickets_root)
    wt = Path(store.read().worktree)

    (wt / "src/add.mjs").write_text("export function add(a, b) { return a + b; }\n", encoding="utf-8")
    (wt / "test/add.test.mjs").write_text(
        'import assert from "node:assert/strict";\nimport { it } from "node:test";\n'
        'import { add } from "../src/add.mjs";\n'
        'it("leaks global", () => { globalThis.__LEAKED_TEST_GLOBAL = 123; assert.equal(add(2, 3), 5); });\n',
        encoding="utf-8",
    )
    git(wt, "add", "src/add.mjs", "test/add.test.mjs")
    git(wt, "commit", "-m", "fix: add + leaky test")
    with store.transaction() as st:
        st.head_sha = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()

    res = run_test_quality(store, store.read(), cfg, run_mutation=False)
    assert res["passed"] is False
    assert "__LEAKED_TEST_GLOBAL" in res["head"]["leaked_globals"]
    assert any(f["code"] == "GLOBAL_LEAK" for f in res["findings"])
