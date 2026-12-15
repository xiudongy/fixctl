"""End-to-end real Git repository tests covering the complete fixctl lifecycle, base drift, revise, and ephemeral teardown."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from fixctl.cli import main
from fixctl.core.config import load_config
from fixctl.core.git_ops import current_head
from fixctl.core.seals import record_file_seal, record_head_seal
from fixctl.core.state import TicketStore
from tests.conftest import git


def _configure_python_test_cmd(repo: Path) -> None:
    cfg_path = repo / ".fixctl.toml"
    text = cfg_path.read_text(encoding="utf-8")
    # Ensure pytest runs via the active Python interpreter reliably inside any test venv
    py = sys.executable
    lines = []
    for line in text.splitlines():
        if line.startswith("test_cmd ="):
            lines.append(f'test_cmd = "{py} -m pytest -q --junitxml={{junit}}"')
        elif line.startswith("related_cmd ="):
            lines.append(f'related_cmd = "{py} -m pytest -q --junitxml={{junit}} {{files}}"')
        else:
            lines.append(line)
    cfg_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_full_e2e_python_bugfix_and_incremental_revise(
    python_bug_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIXCTL_AGENT_SEALS", "1")
    repo = python_bug_repo

    # 1. Init & configure offline local mode
    assert main(["--repo", str(repo), "init"]) == 0
    _configure_python_test_cmd(repo)

    # 2. Intake
    assert (
        main(
            ["--repo", str(repo), "intake", "#418", "--offline", "--title", "Discount underflows below zero"]
        )
        == 0
    )
    assert main(["--repo", str(repo), "done", "GH-418", "intake"]) == 0

    cfg = load_config(repo)
    store = TicketStore("GH-418", cfg.tickets_root)
    state = store.read()
    base_sha = state.base_sha
    wt = Path(state.worktree)

    # 3. Repro: define ac.json + executable repro/run.sh (same script for base & fix)
    store.write_json(
        "ac.json",
        {
            "items": [
                {
                    "id": "AC-1",
                    "kind": "defect",
                    "description": "Discount never returns negative total",
                    "level": "unit",
                },
                {
                    "id": "AC-2",
                    "kind": "guard",
                    "description": "Normal discount still subtracts accurately",
                    "level": "unit",
                },
            ]
        },
    )
    run_sh = store.path("repro/run.sh")
    run_sh.parent.mkdir(parents=True, exist_ok=True)
    run_sh.write_text(
        f"#!/usr/bin/env bash\nset -euo pipefail\n"
        f"{sys.executable} - <<'PY'\n"
        "import json, os, sys\n"
        "sys.path.insert(0, os.getcwd())\n"
        "from src.calc import add_discount\n"
        "log = os.environ['FIXCTL_AC_LOG']\n"
        "r1 = add_discount(50, 80)\n"
        "r2 = add_discount(100, 20)\n"
        "with open(log, 'w') as f:\n"
        "    f.write(json.dumps({'ac': 'AC-1', 'status': 'pass' if r1 == 0 else 'fail', 'level': 'unit'}) + '\\n')\n"
        "    f.write(json.dumps({'ac': 'AC-2', 'status': 'pass' if r2 == 80 else 'fail', 'level': 'unit'}) + '\\n')\n"
        "sys.exit(0 if (r1 == 0 and r2 == 80) else 1)\n"
        "PY\n",
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "verify", "GH-418", "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", "GH-418", "repro"]) == 0

    # Adversarial check: mutating ac.json after repro freeze must be caught later!
    # 4. Diagnose (with real git citation)
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {
                "file": "src/calc.py",
                "line": 3,
                "sha": base_sha,
                "why": "add_discount returns raw subtotal - discount without clamping at 0",
            },
            "affected_acs": ["AC-1"],
            "evidence": [f"src/calc.py:3@{base_sha[:10]} returns -30 for add_discount(50, 80)"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-418", "diagnose"]) == 0

    # 5. Scope: scan + plan + independent sealed plan review
    assert main(["--repo", str(repo), "scan", "GH-418", "--pattern", "subtotal - discount"]) == 0
    store.write_json(
        "scope.json",
        {
            "fix_plan": [
                {"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "max(0, subtotal - discount)"}
            ],
            "hits": [{"file": "src/calc.py", "line": 3, "label": "same", "action": "fix_here"}],
        },
    )

    with store.transaction() as st:
        st.review_reasons = ["authorization rules changed"]
    # `next` issues plan review P1-plan
    assert main(["--repo", str(repo), "next", "GH-418"]) == 0
    store.write_json(
        "review-P1-plan.json",
        {"review_id": "P1-plan", "kind": "plan", "head": None, "verdict": "approve", "findings": []},
    )
    record_file_seal(store, "review-P1-plan.json", agent="reviewer-plan")
    assert main(["--repo", str(repo), "done", "GH-418", "scope"]) == 0

    # 6. Fix inside isolated worktree (primary repo stays untouched!)
    (wt / "src" / "calc.py").write_text(
        "def add_discount(subtotal: int, discount: int) -> int:\n"
        "    return max(0, subtotal - discount)\n\n"
        "def compute_tax(amount: int, rate_pct: int) -> int:\n"
        "    return (amount * rate_pct) // 100\n",
        encoding="utf-8",
    )
    (wt / "tests" / "test_calc.py").write_text(
        "from src.calc import add_discount, compute_tax\n\n"
        "def test_basic_discount():\n"
        "    assert add_discount(100, 20) == 80\n\n"
        "def test_discount_clamps_to_zero():\n"
        "    assert add_discount(50, 80) == 0\n\n"
        "def test_basic_tax():\n"
        "    assert compute_tax(200, 10) == 20\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py", "tests/test_calc.py")
    git(wt, "commit", "-m", "fix(GH-418): clamp discount at zero")
    head1 = current_head(wt)

    # Confirm primary repo still has original base commit untouched
    assert current_head(repo) == base_sha

    assert main(["--repo", str(repo), "risk", "GH-418"]) == 0
    assert main(["--repo", str(repo), "related", "GH-418"]) == 0
    assert main(["--repo", str(repo), "verify-tests", "GH-418"]) == 0

    # Fix gate MUST fail without fixer seal!
    assert main(["--repo", str(repo), "done", "GH-418", "fix"]) == 1
    record_head_seal(store, head1, agent="fixer-1")
    assert main(["--repo", str(repo), "done", "GH-418", "fix"]) == 0

    from fixctl.core.evidence import evidence_digest

    assert main(["--repo", str(repo), "verify", "GH-418"]) == 0
    assert main(["--repo", str(repo), "done", "GH-418", "verify"]) == 0
    # 7. Blind independent review (attack + tests)
    assert main(["--repo", str(repo), "next", "GH-418"]) == 0
    store.write_json(
        "review-R1-attack.json",
        {"review_id": "R1-attack", "kind": "attack", "head": head1, "verdict": "approve", "findings": []},
    )
    record_file_seal(store, "review-R1-attack.json", agent="rev-attack")
    store.write_json(
        "review-R1-tests.json",
        {
            "review_id": "R1-tests",
            "kind": "tests",
            "head": head1,
            "verdict": "approve",
            "findings": [],
            "evidence_digest": evidence_digest(store),
        },
    )
    record_file_seal(store, "review-R1-tests.json", agent="rev-tests")
    assert main(["--repo", str(repo), "done", "GH-418", "review"]) == 0

    # 9. Render + Publish + Done Publish
    assert main(["--repo", str(repo), "render", "GH-418"]) == 0
    pr_body = store.path("render/pr_body.md").read_text(encoding="utf-8")
    assert "**Verdict:** `Fixed`" in pr_body
    assert "| `AC-1` | defect | unit | `fail` | `pass` | **PASS** |" in pr_body

    assert main(["--repo", str(repo), "publish", "GH-418"]) == 0
    assert main(["--repo", str(repo), "done", "GH-418", "publish"]) == 0

    snapshot = store.read_json("scorecard.json")
    assert snapshot["stopped_reason"] == "done"
    assert snapshot["first_round_pass"]
    assert snapshot["engineering_seconds"] is not None
    assert main(["--repo", str(repo), "scorecard", "--all", "--last", "1", "--timeline"]) == 0
    # Keep delivery telemetry without generating new project memory.
    assert not store.path("harvest.json").exists()
    assert main(["--repo", str(repo), "scorecard", "GH-418"]) == 0
    sc = store.read_json("scorecard.json")
    assert sc["label"] == "Fixed"
    assert sc["stopped_reason"] == "done"

    # 11. Post-publish Incremental Revision (`revise`): changed tests invalidate the old overlay
    assert (
        main(
            [
                "--repo",
                str(repo),
                "revise",
                "GH-418",
                "--source",
                "review",
                "--summary",
                "Add edge test",
            ]
        )
        == 0
    )
    (wt / "tests" / "test_calc.py").write_text(
        (wt / "tests" / "test_calc.py").read_text(encoding="utf-8")
        + "\ndef test_equal_discount():\n    assert add_discount(50, 50) == 0\n",
        encoding="utf-8",
    )
    git(wt, "add", "tests/test_calc.py")
    git(wt, "commit", "-m", "test(GH-418): add boundary test")
    head2 = current_head(wt)
    record_head_seal(store, head2, agent="fixer-rev")
    assert main(["--repo", str(repo), "risk", "GH-418"]) == 0
    assert main(["--repo", str(repo), "related", "GH-418"]) == 0
    assert main(["--repo", str(repo), "verify-tests", "GH-418"]) == 0
    assert main(["--repo", str(repo), "done", "GH-418", "fix"]) == 0

    # Changing the test overlay invalidates both verification sides and prior reviews.
    from fixctl.core.engine import compute_next
    from fixctl.core.models import Step

    assert "effective_track" not in (store.read().active_revision or {})
    assert main(["--repo", str(repo), "publish", "GH-418"]) == 1
    assert compute_next(store, cfg).step == Step.VERIFY
    assert main(["--repo", str(repo), "verify", "GH-418"]) == 0
    assert not store.read_json("verify.json")["reused_base"]
    review = compute_next(store, cfg)
    assert review.step == Step.REVIEW
    for item in review.parallel_tasks:
        rid = item["review_id"]
        data = dict(review_id=rid, kind=item["kind"], head=head2, verdict="approve", findings=[])
        if item["kind"] == "tests":
            data["evidence_digest"] = evidence_digest(store)
        name = f"review-{rid}.json"
        store.write_json(name, data)
        record_file_seal(store, name, agent=rid)
    assert main(["--repo", str(repo), "done", "GH-418", "review"]) == 0
    assert main(["--repo", str(repo), "publish", "GH-418"]) == 0
    assert "**Verdict:** `Fixed`" in store.path("render/pr_body.md").read_text(encoding="utf-8")
    assert main(["--repo", str(repo), "done", "GH-418", "publish"]) == 0
    assert len(store.read().revisions) == 1
    assert store.read_json("scorecard.json")["first_published_at"] == snapshot["first_published_at"]


def test_base_drift_reopens_diagnose_and_scope(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-10", "--offline", "--title", "Base drift"]) == 0
    assert main(["--repo", str(repo), "done", "GH-10", "intake"]) == 0

    cfg = load_config(repo)
    store = TicketStore("GH-10", cfg.tickets_root)
    base1 = store.read().base_sha
    store.write_json(
        "ac.json", {"items": [{"id": "AC-1", "kind": "defect", "description": "bug", "level": "unit"}]}
    )
    store.path("repro").mkdir(parents=True, exist_ok=True)
    store.path("repro/run.sh").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    assert main(["--repo", str(repo), "verify", "GH-10", "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", "GH-10", "repro"]) == 0
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base1,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base1, "why": "missing clamp"},
            "affected_acs": ["AC-1"],
            "evidence": ["repro"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-10", "diagnose"]) == 0

    # Simulate upstream commit on main modifying line 3 of src/calc.py
    (repo / "src" / "calc.py").write_text(
        "def add_discount(subtotal: int, discount: int) -> int:\n"
        "    # upstream touched this line\n"
        "    return subtotal - discount + 0\n\n"
        "def compute_tax(amount: int, rate_pct: int) -> int:\n"
        "    return (amount * rate_pct) // 100\n",
        encoding="utf-8",
    )
    git(repo, "add", "src/calc.py")
    git(repo, "commit", "-m", "upstream edit on calc.py")
    new_main = current_head(repo)

    # `fixctl next` detects base drift, advances base_sha AND worktree HEAD, and reopens repro/diagnose/scope
    assert main(["--repo", str(repo), "next", "GH-10"]) == 0
    st = store.read()
    assert st.base_sha == new_main
    assert current_head(Path(st.worktree)) == new_main
    assert all(g.step not in ("repro", "diagnose", "scope") for g in st.gates)


def test_ephemeral_verifier_guarantees_teardown_even_on_failure(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    marker_up = repo / ".ephemeral-up"
    marker_down = repo / ".ephemeral-down"

    cfg_path = repo / ".fixctl.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8").replace(
            'mode = "worktree"',
            f'mode = "ephemeral"\n'
            f'up = "touch {marker_up}"\n'
            f'health = "test -f {marker_up}"\n'
            f'down = "touch {marker_down}"',
        ),
        encoding="utf-8",
    )

    assert main(["--repo", str(repo), "intake", "GH-88", "--offline", "--title", "Ephemeral teardown"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-88", cfg.tickets_root)
    store.write_json(
        "ac.json", {"items": [{"id": "AC-1", "kind": "defect", "description": "fails", "level": "api"}]}
    )
    run_sh = store.path("repro/run.sh")
    run_sh.parent.mkdir(parents=True, exist_ok=True)
    run_sh.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")

    assert main(["--repo", str(repo), "verify", "GH-88", "--side", "base"]) == 0
    assert marker_up.is_file()
    assert marker_down.is_file()
    verify = store.read_json("verify.json")
    assert verify["base"]["lifecycle"]["torn_down"] is True
