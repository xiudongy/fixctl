"""Additional adversarial contract tests: AC freeze tampering, high-severity review defer block, revise base-proof reuse, and CLI offline T0."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from fixctl.cli import main
from fixctl.core.config import load_config
from fixctl.core.git_ops import current_head
from fixctl.core.seals import record_file_seal, record_head_seal
from fixctl.core.state import TicketStore
from tests.conftest import check_unchanged_tests, git


def test_mutating_ac_or_script_after_freeze_blocks_downstream_gates(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-201", "--offline", "--title", "Freeze tamper"]) == 0
    assert main(["--repo", str(repo), "done", "GH-201", "intake"]) == 0

    cfg = load_config(repo)
    store = TicketStore("GH-201", cfg.tickets_root)
    base_sha = store.read().base_sha
    store.write_json(
        "ac.json",
        {"items": [{"id": "AC-1", "kind": "defect", "description": "Original defect", "level": "unit"}]},
    )
    run_sh = store.path("repro/run.sh")
    run_sh.parent.mkdir(parents=True, exist_ok=True)
    run_sh.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")

    assert main(["--repo", str(repo), "verify", "GH-201", "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", "GH-201", "repro"]) == 0

    # Tamper with ac.json after freeze (weakening description / changing defect criteria)
    store.write_json(
        "ac.json",
        {"items": [{"id": "AC-1", "kind": "defect", "description": "Weakened criteria", "level": "unit"}]},
    )
    store.write_json(
        "scope.json",
        {"fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "fix"}], "hits": []},
    )
    assert main(["--repo", str(repo), "done", "GH-201", "scope"]) == 1

    # Restore ac.json, now tamper with repro/run.sh
    store.write_json(
        "ac.json",
        {"items": [{"id": "AC-1", "kind": "defect", "description": "Original defect", "level": "unit"}]},
    )
    run_sh.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    assert main(["--repo", str(repo), "done", "GH-201", "scope"]) == 1


def test_high_severity_finding_cannot_be_deferred_without_human_waiver(
    python_bug_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIXCTL_AGENT_SEALS", "0")
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    path = repo / ".fixctl.toml"
    path.write_text(path.read_text().replace("[verifier]", '[verifier]\ncost = "expensive"'))
    assert main(["--repo", str(repo), "intake", "GH-202", "--offline", "--title", "Waiver gate"]) == 0
    assert main(["--repo", str(repo), "done", "GH-202", "intake"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-202", cfg.tickets_root)
    base_sha = store.read().base_sha
    wt = Path(store.read().worktree)

    # Pass prerequisite steps cleanly (repro -> diagnose -> scope -> fix)
    store.write_json(
        "ac.json", {"items": [{"id": "AC-1", "kind": "defect", "description": "bug", "level": "unit"}]}
    )
    store.path("repro").mkdir(parents=True, exist_ok=True)
    store.path("repro/run.sh").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    assert main(["--repo", str(repo), "verify", "GH-202", "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", "GH-202", "repro"]) == 0
    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "bug"},
            "affected_acs": ["AC-1"],
            "evidence": ["e"],
        },
    )
    assert main(["--repo", str(repo), "done", "GH-202", "diagnose"]) == 0
    store.write_json(
        "scope.json", {"fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha}], "hits": []}
    )
    assert main(["--repo", str(repo), "done", "GH-202", "scope"]) == 0

    (wt / "src" / "calc.py").write_text(
        (wt / "src" / "calc.py")
        .read_text(encoding="utf-8")
        .replace("return subtotal - discount", "return max(0, subtotal - discount)"),
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "fix(GH-202): clamp")
    head = current_head(wt)
    assert main(["--repo", str(repo), "risk", "GH-202"]) == 0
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
    check_unchanged_tests(repo, "GH-202")
    assert main(["--repo", str(repo), "done", "GH-202", "fix"]) == 0

    # Issue review and write a high-severity finding
    from fixctl.core.state import ReviewIssue, utc_now

    with store.transaction() as st:
        st.reviews.append(
            ReviewIssue(
                id="R1-combined",
                kind="combined",
                round=1,
                head=head,
                file="review-R1-combined.json",
                issued_at=utc_now(),
            )
        )
    store.write_json(
        "review-R1-combined.json",
        {
            "review_id": "R1-combined",
            "kind": "combined",
            "head": head,
            "verdict": "changes_requested",
            "findings": [
                {
                    "id": "R1-combined.1",
                    "severity": "high",
                    "file": "src/calc.py",
                    "line": 3,
                    "summary": "Missing negative input check",
                }
            ],
        },
    )
    store.write_json(
        "dispositions-1.json",
        {"items": [{"finding": "R1-combined.1", "action": "defer", "evidence": "later"}]},
    )

    # Must FAIL without human waiver
    assert main(["--repo", str(repo), "done", "GH-202", "review"]) == 1

    # Human records waiver -> now gate passes, and label caps at Partly fixed
    assert (
        main(
            [
                "--repo",
                str(repo),
                "waive",
                "GH-202",
                "review",
                "--author",
                "alice",
                "--reason",
                "tracked in #299",
            ]
        )
        == 0
    )
    assert main(["--repo", str(repo), "done", "GH-202", "review"]) == 0


def test_revise_proof_reuses_verified_base_evidence(
    python_bug_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIXCTL_AGENT_SEALS", "0")
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert main(["--repo", str(repo), "intake", "GH-203", "--offline", "--title", "Base proof reuse"]) == 0
    assert main(["--repo", str(repo), "done", "GH-203", "intake"]) == 0

    cfg = load_config(repo)
    store = TicketStore("GH-203", cfg.tickets_root)
    wt = Path(store.read().worktree)
    store.write_json(
        "ac.json",
        {"items": [{"id": "AC-1", "kind": "defect", "description": "Clamps to 0", "level": "unit"}]},
    )
    run_sh = store.path("repro/run.sh")
    run_sh.parent.mkdir(parents=True, exist_ok=True)
    run_sh.write_text(
        f'#!/usr/bin/env bash\n{sys.executable} -c "import json, os, sys; sys.path.insert(0, os.getcwd()); '
        "from src.calc import add_discount; r = add_discount(10, 50); "
        "open(os.environ['FIXCTL_AC_LOG'], 'w').write(json.dumps({'ac':'AC-1','status':'pass' if r==0 else 'fail','level':'unit'})+'\\n'); "
        'sys.exit(0 if r==0 else 1)"\n',
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "verify", "GH-203", "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", "GH-203", "repro"]) == 0

    (wt / "src" / "calc.py").write_text(
        (wt / "src" / "calc.py")
        .read_text(encoding="utf-8")
        .replace("return subtotal - discount", "return max(0, subtotal - discount)"),
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "fix(GH-203): clamp")
    head1 = current_head(wt)
    record_head_seal(store, head1, agent="fixer-1")
    with store.transaction() as st:
        st.head_sha = head1
        from fixctl.core.state import GateRecord, utc_now

        for step in ("diagnose", "scope", "fix"):
            st.gates.append(GateRecord(step, True, head1, utc_now()))
    from tests.conftest import approve_verified_change

    approve_verified_change(repo, store)
    assert main(["--repo", str(repo), "publish", "GH-203"]) == 0
    v1 = store.read_json("verify.json")
    assert v1["reused_base"] is False

    # Open follow-up revision on proof track -> verify MUST reuse prior base-side proof!
    assert (
        main(
            [
                "--repo",
                str(repo),
                "revise",
                "GH-203",
                "--source",
                "review",
                "--summary",
                "Tidy comment",
                "--track",
                "proof",
            ]
        )
        == 0
    )
    (wt / "src" / "calc.py").write_text(
        "# clean\n" + (wt / "src" / "calc.py").read_text(encoding="utf-8"), encoding="utf-8"
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "chore(GH-203): comment")
    with store.transaction() as st:
        st.head_sha = current_head(wt)
        st.gates.append(GateRecord("fix", True, st.head_sha, utc_now()))
    assert main(["--repo", str(repo), "verify", "GH-203"]) == 0
    v2 = store.read_json("verify.json")
    assert v2["reused_base"] is True
    assert v2["fix"]["acs"]["AC-1"]["status"] == "pass"


def test_t0_conclusion_full_offline_flow(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    assert (
        main(
            [
                "--repo",
                str(repo),
                "intake",
                "GH-204",
                "--offline",
                "--title",
                "Works as designed",
                "--t0",
                "by_design",
            ]
        )
        == 0
    )
    assert main(["--repo", str(repo), "done", "GH-204", "intake"]) == 0
    assert main(["--repo", str(repo), "done", "GH-204", "repro"]) == 0
    assert main(["--repo", str(repo), "next", "GH-204"]) == 0

    cfg = load_config(repo)
    store = TicketStore("GH-204", cfg.tickets_root)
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
    record_file_seal(store, "review-R1-conclusion.json", agent="reviewer-t0")
    assert main(["--repo", str(repo), "done", "GH-204", "review"]) == 0
    assert main(["--repo", str(repo), "publish", "GH-204"]) == 0
    assert main(["--repo", str(repo), "done", "GH-204", "publish"]) == 0
    sc = store.read_json("scorecard.json")
    assert sc["label"] == "Not a defect: works as designed"
    assert sc["conclusion"] == "by_design" and "tier" not in sc
