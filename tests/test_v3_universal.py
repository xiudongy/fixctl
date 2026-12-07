"""Comprehensive tests for universal fixctl v3 capabilities (Batch 1 + Batch 2)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from fixctl.adapters.tracker import GitHubCommentChannel
from fixctl.cli import main
from fixctl.core.config import FixctlConfig, GovernanceConfig, PackageConfig, load_config, render_config_toml
from fixctl.core.context_pack import build_ticket_summary
from fixctl.core.engine import compute_next
from fixctl.core.gates import gate_verify
from fixctl.core.git_ops import current_head
from fixctl.core.label import compute_label
from fixctl.core.related import run_related_tests
from fixctl.core.scorecard import build_scorecard
from fixctl.core.state import TicketStore
from fixctl.core.test_quality import (
    _build_test_command,
    _replace_outside_strings,
    generate_micro_mutants,
    run_test_quality,
)
from tests.conftest import git


def _commit_calc_fix(wt: Path, msg: str = "fix: clamp") -> str:
    (wt / "src/calc.py").write_text(
        "def add_discount(subtotal: int, discount: int) -> int:\n"
        "    return max(0, subtotal - discount)\n\n"
        "def compute_tax(amount: int, rate_pct: int) -> int:\n"
        "    return (amount * rate_pct) // 100\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", msg)
    return current_head(wt)


def _boot_repro(repo: Path, ticket: str, *, extra_ac: list[dict[str, object]] | None = None) -> tuple[TicketStore, str]:
    if not (repo / ".fixctl.toml").is_file():
        assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", ticket, "--offline", "--title", f"Ticket {ticket}"]) == 0
    cfg = load_config(repo)
    store = TicketStore(ticket, cfg.tickets_root)
    base_sha = store.read().base_sha
    items: list[dict[str, object]] = [
        {"id": "AC-1", "kind": "defect", "level": "unit", "description": "clamp negative discount"},
    ]
    if extra_ac:
        items.extend(extra_ac)
    store.write_json("ac.json", {"items": items})
    extra_guard_lines = "".join(
        f'echo \'{{"ac":"{it["id"]}","status":"pass","level":"unit"}}\' >> "$FIXCTL_AC_LOG"\n'
        for it in (extra_ac or [])
        if it.get("kind") == "guard"
    )
    store.path("repro").mkdir(parents=True, exist_ok=True)
    store.path("repro/run.sh").write_text(
        "#!/usr/bin/env bash\n"
        "if python3 -c 'from src.calc import add_discount; assert add_discount(10, 50) == 0'; then\n"
        '  echo \'{"ac":"AC-1","status":"pass","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        f"{extra_guard_lines}"
        "  exit 0\n"
        "else\n"
        '  echo \'{"ac":"AC-1","status":"fail","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        f"{extra_guard_lines}"
        "  exit 1\n"
        "fi\n",
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "verify", ticket, "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", ticket, "repro"]) == 0
    return store, base_sha


def test_scope_size_cap_new_file_and_delta_plan_review(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    store, base_sha = _boot_repro(repo, "GH-801")
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "missing clamp"},
            "affected_acs": ["AC-1"],
            "evidence": ["src/calc.py:3"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-801", "diagnose"]) == 0

    # 1. Oversized scope.json (>32 KB) fails `lint` WITHOUT incrementing gate failure count!
    store.write_json(
        "scope.json",
        {
            "hits": [],
            "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "x" * 40000}],
        },
    )
    assert main(["--repo", str(repo), "lint", "GH-801", "scope"]) == 1
    assert store.read().failed_attempts("scope") == 0

    # 2. Concise scope.json with a brand-new file (`new_file: true`) passes citation check -> triggers P1-plan
    store.write_json(
        "scope.json",
        {
            "decisions": ["D1: clamp at zero", "D2: extract helper"],
            "hits": [],
            "fix_plan": [
                {"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp result"},
                {"file": "src/clamp_helper.py", "new_file": True, "change": "add clamp helper"},
            ],
        },
    )
    # `lint` shows review_plan needed without incrementing attempts
    assert main(["--repo", str(repo), "lint", "GH-801", "scope"]) == 1
    assert store.read().failed_attempts("scope") == 0

    cfg = load_config(repo)
    assert cfg.governance.max_plan_rechecks == 2
    p1 = compute_next(store, cfg)
    assert p1.review_id == "P1-plan"
    assert store.path("scope-P1.json").is_file()

    # Reject P1-plan, update scope.json -> P2-plan gets delta pack (`plan-delta-P2.md`) and delta_reviewer!
    store.write_json(
        "review-P1-plan.json",
        {
            "review_id": "P1-plan",
            "kind": "plan",
            "verdict": "changes_requested",
            "findings": [{"id": "P1", "severity": "medium", "title": "mention negative discount guard"}],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-801", "scope"]) == 1
    store.write_json(
        "scope.json",
        {
            "decisions": ["D1: clamp at zero", "D2: extract helper", "D3: reject negative discount"],
            "hits": [],
            "fix_plan": [
                {"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp result & guard"},
                {"file": "src/clamp_helper.py", "new_file": True, "change": "add clamp helper"},
            ],
        },
    )
    p2 = compute_next(store, cfg)
    assert p2.review_id == "P2-plan"
    assert "plan-delta-P2.md" in p2.brief
    delta_text = store.path("plan-delta-P2.md").read_text(encoding="utf-8")
    assert "mention negative discount guard" in delta_text
    assert "D3: reject negative discount" in delta_text

    # If P2-plan also rejects, reaching max_plan_rechecks=2 stops IMMEDIATELY without a wasted scope rewrite!
    store.write_json(
        "review-P2-plan.json",
        {
            "review_id": "P2-plan",
            "kind": "plan",
            "verdict": "changes_requested",
            "findings": [{"id": "P2", "severity": "high", "title": "still unresolved product choice"}],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-801", "scope"]) == 1
    stopped = compute_next(store, cfg)
    assert stopped.kind == "STOP"
    assert stopped.stop_reason is not None
    assert stopped.stop_reason.value == "plan_review_limit"


def test_verify_honors_human_accept_and_guard_collision_caught(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-802", "--offline", "--title", "Guard & Accept"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-802", cfg.tickets_root)
    base_sha = store.read().base_sha

    # 1. Guard overlapping defect target_files is rejected at `repro` before freeze deadlock
    store.write_json(
        "ac.json",
        {
            "items": [
                {"id": "AC-1", "kind": "defect", "level": "unit", "description": "fix", "target_files": ["tests/test_calc.py"]},
                {"id": "AC-2", "kind": "guard", "level": "unit", "description": "guard", "target_files": ["tests/test_calc.py"]},
            ]
        },
    )
    assert main(["--repo", str(repo), "done", "GH-802", "repro"]) == 1

    # 2. Clean non-overlapping ACs where AC-2 guard later fails on fix -> human `/fixctl accept AC-2` unblocks `verify`!
    store.write_json(
        "ac.json",
        {
            "items": [
                {"id": "AC-1", "kind": "defect", "level": "unit", "description": "clamp discount"},
                {"id": "AC-2", "kind": "guard", "level": "unit", "description": "legacy edge"},
            ]
        },
    )
    store.path("repro").mkdir(parents=True, exist_ok=True)
    store.path("repro/run.sh").write_text(
        "#!/usr/bin/env bash\n"
        "if python3 -c 'from src.calc import add_discount; assert add_discount(10, 50) == 0'; then\n"
        '  echo \'{"ac":"AC-1","status":"pass","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        '  echo \'{"ac":"AC-2","status":"fail","level":"unit"}\' >> "$FIXCTL_AC_LOG"\n'
        "  exit 1\n"
        "else\n"
        '  echo \'{"ac":"AC-1","status":"fail","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        '  echo \'{"ac":"AC-2","status":"pass","level":"unit"}\' >> "$FIXCTL_AC_LOG"\n'
        "  exit 1\n"
        "fi\n",
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "verify", "GH-802", "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", "GH-802", "repro"]) == 0
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["src/calc.py:3"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-802", "diagnose"]) == 0
    store.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp"}]},
    )
    compute_next(store, cfg)
    store.write_json("review-P1-plan.json", {"review_id": "P1-plan", "kind": "plan", "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", "GH-802", "scope"]) == 0

    wt = Path(store.read().worktree)
    _commit_calc_fix(wt)
    assert main(["--repo", str(repo), "risk", "GH-802"]) == 0
    assert main(["--repo", str(repo), "related", "GH-802"]) == 0
    assert main(["--repo", str(repo), "done", "GH-802", "fix"]) == 0
    head = store.read().head_sha
    compute_next(store, cfg)
    store.write_json("review-R1-attack.json", {"review_id": "R1-attack", "kind": "attack", "head": head, "verdict": "approve", "findings": []})
    store.write_json("review-R1-tests.json", {"review_id": "R1-tests", "kind": "tests", "head": head, "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", "GH-802", "review"]) == 0

    # Without human acceptance, verify fails on AC-2
    assert main(["--repo", str(repo), "verify", "GH-802"]) == 1
    # Human explicitly accepts AC-2 -> verify gate NOW passes instead of deadlocking!
    assert main(["--repo", str(repo), "accept", "GH-802", "AC-2", "--author", "alice", "--reason", "expected behavior change"]) == 0
    assert main(["--repo", str(repo), "done", "GH-802", "verify"]) == 0


def test_surgical_base_drift_and_summary_overlap_detection(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    # Add a second file so scope drifts independently of repro/diagnose
    (repo / "src/other.py").write_text("def helper() -> int:\n    return 1\n", encoding="utf-8")
    git(repo, "add", "src/other.py")
    git(repo, "commit", "-m", "chore: add other.py")

    store, base_sha = _boot_repro(
        repo,
        "GH-803",
        extra_ac=[],
    )
    # Also create a second active ticket targeting src/calc.py to test overlap detection in `summary`
    assert main(["--repo", str(repo), "intake", "GH-804", "--offline", "--title", "Sibling ticket"]) == 0
    cfg = load_config(repo)
    store2 = TicketStore("GH-804", cfg.tickets_root)
    store2.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "also edit calc"}]},
    )

    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["src/calc.py:3"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-803", "diagnose"]) == 0
    store.write_json(
        "scope.json",
        {
            "hits": [],
            "fix_plan": [
                {"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp"},
                {"file": "src/other.py", "line": 2, "sha": base_sha, "change": "call clamp"},
            ],
        },
    )
    compute_next(store, cfg)
    store.write_json("review-P1-plan.json", {"review_id": "P1-plan", "kind": "plan", "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", "GH-803", "scope"]) == 0

    # `fixctl summary` reports compact digest + overlap with GH-804
    summary = build_ticket_summary(store, store.read(), cfg)
    assert any(ov["ticket"] == "GH-804" and "src/calc.py" in ov["files"] for ov in summary["active_ticket_overlaps"])
    assert main(["--repo", str(repo), "summary", "GH-803"]) == 0

    # Advance `main` ONLY on `src/other.py` (scope drifted, diagnosis/repro untouched!)
    (repo / "src/other.py").write_text("def helper() -> int:\n    return 2\n", encoding="utf-8")
    git(repo, "add", "src/other.py")
    git(repo, "commit", "-m", "chore: bump other.py")

    nxt = compute_next(store, cfg)
    st_after = store.read()
    assert st_after.facts["base_drift_reopened"] == ["scope"]
    assert nxt.step is not None and nxt.step.value == "scope"
    # Frozen repro & diagnosis remain passed!
    assert st_after.last_gate("repro") is not None
    assert st_after.last_gate("diagnose") is not None


def test_related_caches_base_failures_and_discovers_ring2_in_worktree(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    # Introduce a preexisting failing test on base
    (repo / "tests/test_preexisting.py").write_text(
        "from src.calc import add_discount\n\n"
        "def test_preexisting_broken() -> None:\n"
        "    assert add_discount(10, 5) == 999\n",
        encoding="utf-8",
    )
    git(repo, "add", "tests/test_preexisting.py")
    git(repo, "commit", "-m", "test: preexisting failure")

    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-805", "--offline", "--title", "Related cache"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-805", cfg.tickets_root)
    wt = Path(store.read().worktree)
    base_sha = store.read().base_sha

    (wt / "src/calc.py").write_text(
        "def add_discount(subtotal: int, discount: int) -> int:\n"
        "    return max(0, subtotal - discount)\n\n"
        "def compute_tax(amount: int, rate_pct: int) -> int:\n"
        "    return (amount * rate_pct) // 100\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "fix: clamp")
    head = current_head(wt)

    r1 = run_related_tests(repo, wt, base_sha, head, cfg)
    pkg_key = next(iter(r1["packages"]))
    # Ring 2 discovered test_preexisting.py inside .fixctl/worktrees/GH-805!
    assert "tests/test_preexisting.py" in r1["packages"][pkg_key]["ring2"]
    assert r1["passed"] is True
    assert r1["packages"][pkg_key]["base_cached"] is False

    # Second run reuses `.fixctl/cache/base-related-*.json` without creating a base worktree!
    r2 = run_related_tests(repo, wt, base_sha, head, cfg)
    assert r2["passed"] is True
    assert r2["packages"][pkg_key]["base_cached"] is True


def test_micro_mutation_ignores_strings_and_catches_untested_branch(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    store, base_sha = _boot_repro(repo, "GH-806")
    cfg = load_config(repo)
    wt = Path(store.read().worktree)

    # Fix introduces a compound condition (`and`) where tests cover branch A but leave a second condition untested
    (wt / "src/calc.py").write_text(
        "def add_discount(subtotal: int, discount: int) -> int:\n"
        '    note = "true and false == never mutated"\n'
        "    if subtotal >= 0 and discount > 0:\n"
        "        return max(0, subtotal - discount)\n"
        "    return subtotal\n\n"
        "def compute_tax(amount: int, rate_pct: int) -> int:\n"
        "    return (amount * rate_pct) // 100\n",
        encoding="utf-8",
    )
    (wt / "tests/test_calc.py").write_text(
        "from src.calc import add_discount\n\n"
        "def test_clamp() -> None:\n"
        "    assert add_discount(10, 50) == 0\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py", "tests/test_calc.py")
    git(wt, "commit", "-m", "fix: compound condition")
    head = subprocess.check_output(["git", "-C", str(wt), "rev-parse", "HEAD"], text=True).strip()
    with store.transaction() as st:
        st.head_sha = head

    mutants = generate_micro_mutants(wt, base_sha, head, ["src/calc.py"])
    # String literal line must NOT produce a mutant; the `and` line MUST produce `and_to_or`!
    assert all("note =" not in m.original for m in mutants)
    assert any(m.kind == "and_to_or" for m in mutants)

    res = run_test_quality(store, store.read(), cfg)
    assert res["passed"] is True  # Advisory micro-mutants never false-block
    assert res["micro_mutation"]["ran"] is True
    # Because test only calls (10, 50) where both halves are True, flipping `and` -> `or` SURVIVES and is surfaced!
    assert any(s["kind"] == "and_to_or" for s in res["micro_mutation"]["survived"])


def test_proof_level_honesty_t0_git_ancestor_and_matrix_validation(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    # 1. T0 fixed_on_main checks `fixed_by_sha` is an ancestor of `base_sha`
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-807", "--offline", "--t0", "fixed_on_main", "--title", "T0"]) == 0
    cfg = load_config(repo)
    store_t0 = TicketStore("GH-807", cfg.tickets_root)
    base_sha = store_t0.read().base_sha
    store_t0.write_json("conclusion.json", {"fixed_by_sha": "deadbeef" * 5})
    assert main(["--repo", str(repo), "done", "GH-807", "repro"]) == 1
    store_t0.write_json("conclusion.json", {"fixed_by_sha": base_sha})
    assert main(["--repo", str(repo), "done", "GH-807", "repro"]) == 0

    # 2. Proof-level honesty (`required_level: "e2e"` vs observed `"unit"`)
    store, b2 = _boot_repro(
        repo,
        "GH-808",
        extra_ac=[],
    )
    # Override ac.json with required_level=e2e and verify.json measured at unit
    store.write_json(
        "ac.json",
        {
            "items": [
                {
                    "id": "AC-1",
                    "kind": "defect",
                    "level": "unit",
                    "required_level": "e2e",
                    "description": "real e2e check",
                }
            ]
        },
    )
    with store.transaction() as st:
        st.head_sha = b2
    store.write_json(
        "verify.json",
        {
            "head_sha": b2,
            "base": {"acs": {"AC-1": {"status": "fail", "level": "unit"}}},
            "fix": {"acs": {"AC-1": {"status": "pass", "level": "unit"}}},
        },
    )
    store.write_json("related.json", {"head_sha": b2, "passed": True})
    # Force review gate record for label computation
    with store.transaction() as st:
        from fixctl.core.state import GateRecord, utc_now

        st.gates.append(GateRecord(step="review", passed=True, head=b2, at=utc_now()))
    lbl = compute_label(store, store.read())
    assert lbl.label == "Unit verified (UI/API not exercised)"
    assert "AC-1 proof_level" in lbl.unaccepted_blockers

    # 3. 5-axis matrix evidence check blocks empty "ok" checkbox theater
    store_m, bm = _boot_repro(repo, "GH-809")
    store_m.write_json(
        "diagnosis.json",
        {
            "base_sha": bm,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": bm, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["src/calc.py:3"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-809", "diagnose"]) == 0
    store_m.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": bm, "change": "clamp"}]},
    )
    compute_next(store_m, cfg)
    store_m.write_json("review-P1-plan.json", {"review_id": "P1-plan", "kind": "plan", "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", "GH-809", "scope"]) == 0
    wt = Path(store_m.read().worktree)
    _commit_calc_fix(wt)
    assert main(["--repo", str(repo), "risk", "GH-809"]) == 0
    assert main(["--repo", str(repo), "related", "GH-809"]) == 0
    assert main(["--repo", str(repo), "done", "GH-809", "fix"]) == 0
    hm = store_m.read().head_sha
    compute_next(store_m, cfg)
    store_m.write_json(
        "review-R1-attack.json",
        {
            "review_id": "R1-attack",
            "kind": "attack",
            "head": hm,
            "verdict": "approve",
            "matrix": {"state_concurrency": {"status": "checked", "evidence": ""}},
            "findings": [],
        },
    )
    store_m.write_json("review-R1-tests.json", {"review_id": "R1-tests", "kind": "tests", "head": hm, "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", "GH-809", "review"]) == 1

    # Adding concrete citation passes review gate
    store_m.write_json(
        "review-R1-attack.json",
        {
            "review_id": "R1-attack",
            "kind": "attack",
            "head": hm,
            "verdict": "approve",
            "matrix": {"state_concurrency": {"status": "checked", "evidence": "src/calc.py:1-3 pure function"}},
            "findings": [],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-809", "review"]) == 0
    sc = build_scorecard(store_m)
    assert sc["post_plan_defects"] == 0


def test_risk_gated_plan_review_and_combined_diagnose_scope_and_auto_harvest(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    cfg_path = repo / ".fixctl.toml"
    txt = cfg_path.read_text(encoding="utf-8").replace('provider = "github"', 'provider = "local"').replace(
        "size_review_lines = 50",
        "size_review_lines = 50\ncombine_diagnose_scope = true\nrisk_gated_plan_review = true\nauto_harvest_on_publish = true",
    )
    cfg_path.write_text(txt, encoding="utf-8")

    assert main(["--repo", str(repo), "intake", "GH-810", "--offline", "--title", "Risk-gated fast path"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-810", cfg.tickets_root)
    base_sha = store.read().base_sha
    store.write_json("ac.json", {"items": [{"id": "AC-1", "kind": "defect", "level": "unit", "description": "clamp"}]})
    store.path("repro").mkdir(parents=True, exist_ok=True)
    store.path("repro/run.sh").write_text(
        "#!/usr/bin/env bash\n"
        "if python3 -c 'from src.calc import add_discount; assert add_discount(10, 50) == 0'; then\n"
        '  echo \'{"ac":"AC-1","status":"pass","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        "  exit 0\n"
        "else\n"
        '  echo \'{"ac":"AC-1","status":"fail","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        "  exit 1\n"
        "fi\n",
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "verify", "GH-810", "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", "GH-810", "repro"]) == 0

    # Combined warm diagnose brief mentions writing scope.json too
    nxt_diag = compute_next(store, cfg)
    assert nxt_diag.step is not None and nxt_diag.step.value == "diagnose"
    assert "combined warm mode" in nxt_diag.brief

    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["src/calc.py:3"],
        },
    )
    store.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp"}]},
    )
    assert main(["--repo", str(repo), "done", "GH-810", "diagnose"]) == 0
    # Risk-gated plan review skips P1-plan for 1-file T1 fix!
    assert main(["--repo", str(repo), "done", "GH-810", "scope"]) == 0

    wt = Path(store.read().worktree)
    _commit_calc_fix(wt)
    assert main(["--repo", str(repo), "risk", "GH-810"]) == 0
    assert main(["--repo", str(repo), "related", "GH-810"]) == 0
    assert main(["--repo", str(repo), "done", "GH-810", "fix"]) == 0
    h = store.read().head_sha
    compute_next(store, cfg)
    store.write_json("review-R1-attack.json", {"review_id": "R1-attack", "kind": "attack", "head": h, "verdict": "approve", "findings": []})
    store.write_json("review-R1-tests.json", {"review_id": "R1-tests", "kind": "tests", "head": h, "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", "GH-810", "review"]) == 0
    assert main(["--repo", str(repo), "verify", "GH-810"]) == 0
    assert main(["--repo", str(repo), "publish", "GH-810"]) == 0
    # Auto-harvest ran AFTER publish state commit so harvest.json sees the passed publish gate!
    assert store.path("harvest.json").is_file()
    harvest = store.read_json("harvest.json")
    assert harvest.get("ticket") == "GH-810"


def test_new_file_abuse_and_guard_plan_collision_blocked(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    store, base_sha = _boot_repro(
        repo,
        "GH-811",
        extra_ac=[
            {
                "id": "AC-2",
                "kind": "guard",
                "level": "unit",
                "description": "preserve calc behavior",
                "target_files": ["./src/calc.py"],
            }
        ],
    )
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "missing clamp"},
            "affected_acs": ["AC-1"],
            "evidence": ["src/calc.py:3"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-811", "diagnose"]) == 0

    # 1. `new_file: true` on an existing file MUST be rejected
    store.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "new_file": True, "change": "bypass citation"}]},
    )
    assert main(["--repo", str(repo), "lint", "GH-811", "scope"]) == 1

    # 2. `new_file: true` on traversal / absolute / .git / .fixctl paths MUST be rejected
    for bad_path in ("../escape.py", "/tmp/evil.py", ".git/hooks/pre-commit", ".fixctl/secret.json"):
        store.write_json(
            "scope.json",
            {"hits": [], "fix_plan": [{"file": bad_path, "new_file": True, "change": "bad"}]},
        )
        assert main(["--repo", str(repo), "lint", "GH-811", "scope"]) == 1

    # 3. Valid plan targeting src/calc.py collides with guard AC-2 target_files -> rejected at scope!
    store.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp"}]},
    )
    assert main(["--repo", str(repo), "lint", "GH-811", "scope"]) == 1


def test_surgical_drift_invalidates_stale_plan_review_and_normalizes_dot_slash(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    (repo / "src/other.py").write_text("def helper() -> int:\n    return 1\n", encoding="utf-8")
    git(repo, "add", "src/other.py")
    git(repo, "commit", "-m", "chore: add other.py")

    store, base_sha = _boot_repro(
        repo,
        "GH-812",
        extra_ac=[
            {"id": "AC-2", "kind": "guard", "level": "unit", "description": "other guard", "target_files": ["./src/other.py"]}
        ],
    )
    cfg = load_config(repo)
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["src/calc.py:3"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-812", "diagnose"]) == 0
    store.write_json(
        "scope.json",
        {
            "hits": [],
            "fix_plan": [
                {"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp"},
                {"file": "src/brand_new.py", "new_file": True, "change": "new helper"},
            ],
        },
    )
    compute_next(store, cfg)
    store.write_json("review-P1-plan.json", {"review_id": "P1-plan", "kind": "plan", "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", "GH-812", "scope"]) == 0

    # Land `src/brand_new.py` on main -> collides with `new_file: true` -> reopens scope AND clears stale P1-plan!
    (repo / "src/brand_new.py").write_text("X = 1\n", encoding="utf-8")
    git(repo, "add", "src/brand_new.py")
    git(repo, "commit", "-m", "feat: upstream adds brand_new.py")

    nxt = compute_next(store, cfg)
    st = store.read()
    assert nxt.step is not None and nxt.step.value == "scope"
    assert st.facts["base_drift_reopened"] == ["scope"]
    assert not [r for r in st.reviews if r.kind == "plan"]
    assert st.facts.get("superseded_plan_reviews")

    # Even after fixing scope.json citations, stale pre-drift P1-plan cannot be reused -> lint fails demanding fresh review
    store.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp"}]},
    )
    assert main(["--repo", str(repo), "lint", "GH-812", "scope"]) == 1

    # Also verify `./src/other.py` in AC-2 target_files matches upstream drift on `src/other.py` and reopens `repro`
    (repo / "src/other.py").write_text("def helper() -> int:\n    return 99\n", encoding="utf-8")
    git(repo, "add", "src/other.py")
    git(repo, "commit", "-m", "chore: touch other.py")
    nxt2 = compute_next(store, cfg)
    assert nxt2.step is not None and nxt2.step.value == "repro"
    assert "repro" in store.read().facts["base_drift_reopened"]


def test_accept_command_parsing_and_defect_vs_guard_semantics(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-813", "--offline", "--title", "Accept semantics"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-813", cfg.tickets_root)
    base_sha = store.read().base_sha

    ch = GitHubCommentChannel(cfg)
    cmds = ch.parse_commands(
        "/fixctl accept GH-802 AC-2: expected behavior change\n"
        "/fixctl accept AC-1 injected: upstream fault\n"
        "/fixctl accept GH-802 AC-1 proof_level: unit is enough",
        "/fixctl",
    )
    assert [c.target for c in cmds] == ["AC-2", "AC-1 injected", "AC-1 proof_level"]

    # Freeze AC-1 with required_level=e2e right from repro
    store.write_json(
        "ac.json",
        {
            "items": [
                {"id": "AC-1", "kind": "defect", "level": "unit", "required_level": "e2e", "description": "defect"},
            ]
        },
    )
    store.path("repro").mkdir(parents=True, exist_ok=True)
    store.path("repro/run.sh").write_text(
        "#!/usr/bin/env bash\n"
        'echo \'{"ac":"AC-1","status":"fail","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        "exit 1\n",
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "verify", "GH-813", "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", "GH-813", "repro"]) == 0
    with store.transaction() as st:
        st.head_sha = base_sha
    store.write_json(
        "verify.json",
        {
            "head_sha": base_sha,
            "base": {"acs": {"AC-1": {"status": "fail", "level": "unit"}}},
            "fix": {"acs": {"AC-1": {"status": "fail", "level": "unit"}}},
        },
    )
    store.write_json("related.json", {"head_sha": base_sha, "passed": True})

    # Bare `AC-1` or `AC-1 proof_level` MUST NOT waive a failing defect AC in gate_verify!
    with store.transaction() as st:
        st.acceptances.append({"item": "AC-1", "reason": "bare", "author": "alice"})
        st.acceptances.append({"item": "AC-1 proof_level", "reason": "proof", "author": "alice"})
    assert gate_verify(store, store.read(), cfg).passed is False

    # Explicit `verify:AC-1` DOES waive the failing defect AC in gate_verify
    with store.transaction() as st:
        st.acceptances.append({"item": "verify:AC-1", "reason": "explicit", "author": "alice"})
    assert gate_verify(store, store.read(), cfg).passed is True

    # Label check: bare `AC-1` does NOT clear `AC-1 proof_level`, while case-insensitive `ac-1 proof_level` DOES
    store.write_json(
        "verify.json",
        {
            "head_sha": base_sha,
            "base": {"acs": {"AC-1": {"status": "fail", "level": "unit"}}},
            "fix": {"acs": {"AC-1": {"status": "pass", "level": "unit"}}},
        },
    )
    with store.transaction() as st:
        from fixctl.core.state import GateRecord, utc_now

        st.acceptances = [{"item": "AC-1", "reason": "bare", "author": "alice"}]
        st.gates.append(GateRecord(step="review", passed=True, head=base_sha, at=utc_now()))
    lbl_unaccepted = compute_label(store, store.read())
    assert "AC-1 proof_level" in lbl_unaccepted.unaccepted_blockers

    with store.transaction() as st:
        st.acceptances = [{"item": "ac-1 proof_level", "reason": "accepted", "author": "alice"}]
    lbl_accepted = compute_label(store, store.read())
    assert "AC-1 proof_level" not in lbl_accepted.unaccepted_blockers


def test_risk_gated_plan_review_still_gates_high_risk_and_siblings(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    (repo / "src/auth_session.py").write_text("def check_auth(tok: str) -> bool:\n    return bool(tok)\n", encoding="utf-8")
    git(repo, "add", "src/auth_session.py")
    git(repo, "commit", "-m", "feat: add auth module")

    assert main(["--repo", str(repo), "init"]) == 0
    cfg_path = repo / ".fixctl.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8").replace(
            "size_review_lines = 50", "size_review_lines = 50\nrisk_gated_plan_review = true"
        ),
        encoding="utf-8",
    )
    store, base_sha = _boot_repro(repo, "GH-814")
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/auth_session.py", "line": 2, "sha": base_sha, "why": "auth"},
            "affected_acs": ["AC-1"],
            "evidence": ["src/auth_session.py:2"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-814", "diagnose"]) == 0

    # 1. Single-file auth path STILL requires P1-plan even under risk_gated_plan_review!
    store.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/auth_session.py", "line": 2, "sha": base_sha, "change": "verify token"}]},
    )
    assert main(["--repo", str(repo), "lint", "GH-814", "scope"]) == 1

    # 2. Single-file non-risk path with >1 same/fix_here sibling hits ALSO still requires P1-plan!
    store.write_json(
        "scope.json",
        {
            "hits": [
                {"file": "src/calc.py", "line": 2, "label": "same", "action": "fix_here"},
                {"file": "src/calc.py", "line": 5, "label": "same", "action": "fix_here"},
            ],
            "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp both"}],
        },
    )
    assert main(["--repo", str(repo), "lint", "GH-814", "scope"]) == 1


def test_related_cache_ignores_timeout_and_empty_infra_crash(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    # Configure a test command that exits 124 (simulating timeout) with no parsed test failures
    cfg_path = repo / ".fixctl.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8")
        .replace('related_cmd = "pytest -q --junitxml={junit} {files}"', 'related_cmd = "exit 124"')
        .replace('test_cmd = "pytest -q --junitxml={junit}"', 'test_cmd = "exit 124"'),
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "intake", "GH-815", "--offline", "--title", "Cache guard"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-815", cfg.tickets_root)
    wt = Path(store.read().worktree)
    base_sha = store.read().base_sha
    head = _commit_calc_fix(wt)

    r1 = run_related_tests(repo, wt, base_sha, head, cfg)
    pkg_key = next(iter(r1["packages"]))
    assert r1["packages"][pkg_key]["base_cached"] is False
    # No poisoned cache entry may be written for timeout / empty-failed_names crashes!
    assert not list(cfg.cache_root.glob("base-related-*.json"))


def test_test_quality_runner_precedence_multiline_comments_and_hygiene_cmd(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    # 1. Explicit custom runner (Vitest) MUST take precedence over `.js` auto-runner
    vitest_pkg = PackageConfig(name="web", path=".", preset="typescript", related_cmd="npx vitest run {files}")
    cmd, _ = _build_test_command(vitest_pkg, repo, ["tests/foo.test.js"], 15)
    assert cmd.startswith("npx vitest run ")

    # 2. Go tests MUST scope to touched package directories, never `./...`
    go_pkg = PackageConfig(name="api", path=".", preset="go", test_cmd="go test -json ./...")
    if subprocess.run(["which", "go"], capture_output=True, text=True).stdout.strip():
        go_cmd, _ = _build_test_command(go_pkg, repo, ["pkg/auth/auth_test.go"], 15, hygiene=False)
        assert "./..." not in go_cmd
        assert "./pkg/auth" in go_cmd

    # 3. C-family `#` private field must NOT truncate line before `&&`
    mut_js = _replace_outside_strings("if (this.#ready && active) return true;", "&&", "||", comment_prefix="//")
    assert mut_js == "if (this.#ready || active) return true;"

    # 4. Multiline Python docstring and C-family `/* ... */` block comment must NOT be mutated
    store, base_sha = _boot_repro(repo, "GH-816")
    cfg = load_config(repo)
    wt = Path(store.read().worktree)
    (wt / "src/calc.py").write_text(
        "def add_discount(subtotal: int, discount: int) -> int:\n"
        '    """\n'
        "    Docstring line with a == b and True that must never mutate.\n"
        '    """\n'
        "    return max(0, subtotal - discount)\n",
        encoding="utf-8",
    )
    (wt / "src/widget.js").write_text(
        "/*\n"
        " * Block comment: a && b === true must never mutate\n"
        " */\n"
        "export function ok(a, b) {\n"
        "  return a.#flag && b;\n"
        "}\n",
        encoding="utf-8",
    )
    (wt / "tests/test_calc.py").write_text(
        "from src.calc import add_discount\n\n"
        "def test_clamp() -> None:\n"
        "    assert add_discount(10, 50) == 0\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py", "src/widget.js", "tests/test_calc.py")
    git(wt, "commit", "-m", "fix: docstring and js comment check")
    head = current_head(wt)
    with store.transaction() as st:
        st.head_sha = head

    py_muts = generate_micro_mutants(wt, base_sha, head, ["src/calc.py"])
    assert py_muts == []
    js_muts = generate_micro_mutants(wt, base_sha, head, ["src/widget.js"])
    assert len(js_muts) == 1
    assert js_muts[0].kind == "and_to_or"
    assert "a.#flag || b" in js_muts[0].mutated

    # 5. Custom `hygiene_cmd` substitutes `{files}` and reports HYGIENE_FAILED without killing head_ok/mutation
    hygiene_marker = wt / ".hygiene-seen.txt"
    cfg_hyg = FixctlConfig(
        repo_root=cfg.repo_root,
        project_name=cfg.project_name,
        packages=(
            PackageConfig(
                name=cfg.packages[0].name,
                path=cfg.packages[0].path,
                preset=cfg.packages[0].preset,
                test_cmd=cfg.packages[0].test_cmd,
                related_cmd=cfg.packages[0].related_cmd,
                hygiene_cmd=f"echo {{files}} > {hygiene_marker} && exit 1",
            ),
        ),
    )
    res_h = run_test_quality(store, store.read(), cfg_hyg)
    assert res_h["head"]["passed"] is True
    assert res_h["mutation"]["ran"] is True
    assert any(f["code"] == "HYGIENE_FAILED" for f in res_h["findings"])
    assert "tests/test_calc.py" in hygiene_marker.read_text(encoding="utf-8")


def test_matrix_edge_cases_t0_empty_sha_doctor_ascii_models_and_scorecard(python_bug_repo: Path, tmp_path: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0

    # 1. T0 fixed_on_main rejects empty `fixed_by_sha` when conclusion.json exists
    assert main(["--repo", str(repo), "intake", "GH-817", "--offline", "--t0", "fixed_on_main", "--title", "T0 empty"]) == 0
    cfg = load_config(repo)
    store_t0 = TicketStore("GH-817", cfg.tickets_root)
    store_t0.write_json("conclusion.json", {"fixed_by_sha": ""})
    assert main(["--repo", str(repo), "done", "GH-817", "repro"]) == 1

    # 2. `gate_review` rejects non-dict matrix, empty {} matrix, and all-`na` matrix + scorecard counts post_plan_defects
    store, bm = _boot_repro(repo, "GH-818")
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": bm,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": bm, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["src/calc.py:3"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-818", "diagnose"]) == 0
    store.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": bm, "change": "clamp"}]},
    )
    compute_next(store, cfg)
    store.write_json("review-P1-plan.json", {"review_id": "P1-plan", "kind": "plan", "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", "GH-818", "scope"]) == 0
    wt = Path(store.read().worktree)
    _commit_calc_fix(wt)
    assert main(["--repo", str(repo), "risk", "GH-818"]) == 0
    assert main(["--repo", str(repo), "related", "GH-818"]) == 0
    assert main(["--repo", str(repo), "done", "GH-818", "fix"]) == 0
    hm = store.read().head_sha

    # Verify tests_reviewer routes separately from attack reviewer in PARALLEL TASKS
    cfg_models = FixctlConfig(
        repo_root=cfg.repo_root,
        project_name=cfg.project_name,
        packages=cfg.packages,
        models=cfg.models.__class__(reviewer="attack-pro", tests_reviewer="tests-fast"),
    )
    nxt_rev = compute_next(store, cfg_models)
    assert any(t["review_id"] == "R1-attack" and t["agent_line"] == "attack-pro" for t in nxt_rev.parallel_tasks)
    assert any(t["review_id"] == "R1-tests" and t["agent_line"] == "tests-fast" for t in nxt_rev.parallel_tasks)

    store.write_json("review-R1-tests.json", {"review_id": "R1-tests", "kind": "tests", "head": hm, "verdict": "approve", "findings": []})
    for bad_matrix in ([], {}, {"state_concurrency": {"status": "na", "evidence": "none"}}):
        store.write_json(
            "review-R1-attack.json",
            {"review_id": "R1-attack", "kind": "attack", "head": hm, "verdict": "approve", "matrix": bad_matrix, "findings": []},
        )
        assert main(["--repo", str(repo), "lint", "GH-818", "review"]) == 1

    # Record a medium finding in R1-attack -> scorecard reports post_plan_defects == 1
    store.write_json(
        "review-R1-attack.json",
        {
            "review_id": "R1-attack",
            "kind": "attack",
            "head": hm,
            "verdict": "changes_requested",
            "findings": [{"id": "A1", "severity": "medium", "title": "edge case missed"}],
        },
    )
    sc = build_scorecard(store)
    assert sc["post_plan_defects"] == 1

    # 3. `doctor` flags non-ASCII worktree_dir
    cfg_path = repo / ".fixctl.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8").replace(
            'worktree_dir = ".fixctl/worktrees"',
            f'worktree_dir = "{tmp_path / "中文路径" / "wt"}"',
        ),
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "doctor"]) == 1

    # 4. `render_config_toml` serializes new v3 fields cleanly
    rendered = render_config_toml(
        FixctlConfig(
            repo_root=repo,
            project_name="demo",
            governance=GovernanceConfig(
                max_plan_rechecks=3,
                scope_max_bytes=20000,
                combine_diagnose_scope=True,
                risk_gated_plan_review=True,
                auto_harvest_on_publish=False,
            ),
            packages=(PackageConfig(name="app", path=".", test_cmd="pytest", hygiene_cmd="ruff check {files}"),),
        )
    )
    assert "max_plan_rechecks = 3" in rendered
    assert "scope_max_bytes = 20000" in rendered
    assert "combine_diagnose_scope = true" in rendered
    assert "risk_gated_plan_review = true" in rendered
    assert "auto_harvest_on_publish = false" in rendered
    assert 'hygiene_cmd = "ruff check {files}"' in rendered
