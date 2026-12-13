from pathlib import Path

import pytest
from test_delivery_verifier import prepare

from fixctl.cli import main
from fixctl.core.config import load_config
from fixctl.core.engine import compute_next, run_done_gate
from fixctl.core.git_ops import current_head, run_git
from fixctl.core.models import Step
from fixctl.core.state import GateRecord, utc_now


def setup_proof(tmp_path: Path, cost: str):
    repo, store = prepare(tmp_path, f'cost="{cost}"')
    cfg = load_config(repo)
    args = ["--repo", str(repo)]
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "done", "GH-8", "repro"]) == 0
    wt = Path(store.read().worktree)
    (wt / "app/calc.py").write_text("def add(a,b): return a+b\n")
    run_git(wt, "commit", "-am", "fix")
    with store.transaction() as st:
        st.head_sha = current_head(wt)
        for step in ("diagnose", "scope", "fix"):
            st.gates.append(GateRecord(step, True, st.head_sha if step == "fix" else None, utc_now()))
    return args, cfg, store


@pytest.mark.parametrize("cost", ["fast", "expensive"])
def test_evidence_review_is_bound_to_actual_proof(tmp_path: Path, cost):
    args, cfg, store = setup_proof(tmp_path, cost)
    if cost == "fast":
        assert main([*args, "verify", "GH-8"]) == 0
    review = compute_next(store, cfg)
    assert review.step == Step.REVIEW
    verdict = {
        "review_id": review.review_id,
        "kind": "combined",
        "head": store.read().head_sha,
        "verdict": "approve",
        "findings": [],
    }
    if cost == "fast":
        assert "evidence_digest=" in review.brief
        verdict["evidence_digest"] = review.brief.split("evidence_digest=")[1][:64]
    store.write_json(Path(review.result_file).name, verdict)
    assert run_done_gate(store, Step.REVIEW, cfg).passed
    if cost == "expensive":
        assert main([*args, "verify", "GH-8"]) == 0
        extra = compute_next(store, cfg)
        assert extra.action == "review_evidence" and extra.session == "fresh"
        assert main([*args, "publish", "GH-8"]) == 1
        assert (
            main([*args, "revise", "GH-8", "--source", "review", "--summary", "before initial delivery"]) == 1
        )
        from fixctl.core.hook import _session_authorized_for_review_file

        with store.transaction() as st:
            st.run = {"id": "main"}
        assert _session_authorized_for_review_file(Path(extra.result_file), "secondary", cfg.tickets_root)
        assert not _session_authorized_for_review_file(Path(extra.result_file), "main", cfg.tickets_root)
        digest = extra.brief.split("evidence_digest=")[1][:64]
        reply = {**verdict, "kind": "evidence", "review_id": extra.review_id, "evidence_digest": digest}
        store.write_json(Path(extra.result_file).name, reply)
        from fixctl.core.seals import record_file_seal

        record_file_seal(store, Path(extra.result_file).name)
        assert main([*args, "done", "GH-8", "evidence"]) == 0
        assert main([*args, "done", "GH-8", "evidence"]) == 0
        Path(extra.result_file).unlink()
        refreshed = compute_next(store, cfg)
        assert refreshed.result_file != extra.result_file
        assert _session_authorized_for_review_file(Path(refreshed.result_file), "secondary", cfg.tickets_root)
        store.write_json(Path(refreshed.result_file).name, {**reply, "review_id": refreshed.review_id})
        record_file_seal(store, Path(refreshed.result_file).name)
        assert main([*args, "done", "GH-8", "evidence"]) == 0
    assert compute_next(store, cfg).step == Step.PUBLISH
    log = store.path(store.read_json("verify.json")["base"]["log"])
    saved = log.read_bytes()
    log.write_text("different red cause")
    assert main([*args, "publish", "GH-8"]) == 1
    assert not store.path("published.json").exists()
    log.write_bytes(saved)
    assert main([*args, "publish", "GH-8"]) == 0
    revision = [*args, "revise", "GH-8", "--source", "review", "--summary", "Address comment"]
    assert main(revision) == 0
    assert compute_next(store, cfg).step == Step.FIX
    assert main([*args, "publish", "GH-8"]) == 1
    assert main(revision) == 1
    assert store.read().active_revision


def test_failed_business_assertion_returns_to_fix(tmp_path: Path):
    args, cfg, store = setup_proof(tmp_path, "fast")
    wt = Path(store.read().worktree)
    (wt / "app/calc.py").write_text("def add(a,b): return a*b\n")
    run_git(wt, "commit", "-am", "incorrect")
    with store.transaction() as st:
        st.head_sha = current_head(wt)
        st.gates.append(GateRecord("fix", True, st.head_sha, utc_now()))
    assert main([*args, "verify", "GH-8"]) == 1
    assert compute_next(store, cfg).action == "rework_fix"


def test_same_head_rerun_needs_only_evidence_and_missing_review_blocks(tmp_path: Path):
    args, cfg, store = setup_proof(tmp_path, "fast")
    assert main([*args, "verify", "GH-8"]) == 0
    review = compute_next(store, cfg)
    verdict = {
        "review_id": review.review_id,
        "kind": "combined",
        "head": store.read().head_sha,
        "verdict": "approve",
        "findings": [],
        "evidence_digest": review.brief.split("evidence_digest=")[1][:64],
    }
    file = Path(review.result_file)
    store.write_json(file.name, verdict)
    assert run_done_gate(store, Step.REVIEW, cfg).passed
    assert main([*args, "verify", "GH-8"]) == 0
    extra = compute_next(store, cfg)
    assert extra.action == "review_evidence"
    store.write_json(
        Path(extra.result_file).name,
        {
            **verdict,
            "kind": "evidence",
            "review_id": extra.review_id,
            "evidence_digest": extra.brief.split("evidence_digest=")[1][:64],
        },
    )
    assert main([*args, "done", "GH-8", "evidence"]) == 0
    file.unlink()
    assert main([*args, "publish", "GH-8"]) == 1
    assert compute_next(store, cfg).action == "review_code"
