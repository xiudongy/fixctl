"""Identity of verification inputs and local evidence. Never execute a harvested command."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from fixctl.core.acceptance import (
    LEVEL_RANK,
    AcItem,
    ac_digest,
    check_scripts_digest,
    failed_controls,
    load_acs,
    verify_freeze,
)
from fixctl.core.config import FixctlConfig
from fixctl.core.git_ops import changed_files, current_head, is_dirty, is_test_file, run_git
from fixctl.core.models import GateOutcome, RevisionTrack, Step, Tier
from fixctl.core.seals import seals_enforced, sha256_file, verify_file_seal
from fixctl.core.state import TicketState, TicketStore


def overlay_inputs(cfg: FixctlConfig, state: TicketState) -> dict[str, bytes]:
    """Snapshot the test bytes that will run on base, including uncommitted repro tests."""
    wt = Path(state.worktree)
    if state.head_sha and state.head_sha != state.base_sha:
        paths = changed_files(wt, state.base_sha, state.head_sha)
        # A test-only fix must leave the broken test on base.
        if all(is_test_file(rel, cfg.package_for_file(rel).test_globs) for rel in paths):
            return {}
    else:
        tracked = run_git(wt, "diff", "--name-only", "-z", "HEAD")
        new = run_git(wt, "ls-files", "--others", "--exclude-standard", "-z")
        if tracked.code or new.code:
            raise RuntimeError("Cannot enumerate regression tests in the ticket worktree")
        paths = (tracked.stdout + new.stdout).split("\0")
    return {
        rel: (wt / rel).read_bytes()
        for rel in sorted(set(paths))
        if rel and is_test_file(rel, cfg.package_for_file(rel).test_globs) and (wt / rel).is_file()
    }


def input_digest(cfg: FixctlConfig, overlay: dict[str, bytes]) -> str:
    """Bind the runner, environment and exact test overlay to the receipt."""
    h = hashlib.sha256(repr((cfg.verifier, cfg.packages, cfg.worktree_setup_cmd)).encode())
    for rel, data in sorted(overlay.items()):
        h.update(rel.encode() + b"\0")
        h.update(hashlib.sha256(data).digest())
    return h.hexdigest()


def valid_log(store: TicketStore, side: dict[str, Any]) -> bool:
    name = side.get("log")
    if not isinstance(name, str) or not name.startswith("logs/"):
        return False
    path = store.path(name)
    if path.is_symlink() or path.parent != store.path("logs") or not path.is_file():
        return False
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest() == side.get("log_sha256")


def requires_proof(state: TicketState) -> bool:
    """Code delivery and proof-bearing revisions require independently reviewed evidence."""
    track = (state.active_revision or {}).get("effective_track")
    return state.tier != Tier.T0 and track not in (RevisionTrack.LITE, RevisionTrack.UNIT)


def evidence_digest(store: TicketStore) -> str:
    path = store.path("verify.json")
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def verification_error(
    store: TicketStore,
    state: TicketState,
    cfg: FixctlConfig,
    record: dict[str, Any],
    items: list[AcItem],
    *,
    base_only: bool,
) -> str:
    """Apply identical proof requirements before freezing the Oracle and at delivery."""
    if (
        record.get("base_sha") != state.base_sha
        or record.get("head_sha") != state.head_sha
        or record.get("ac_digest") != ac_digest(items)
        or record.get("scripts_digest") != check_scripts_digest(store)
        or record.get("input_digest") != input_digest(cfg, overlay_inputs(cfg, state))
    ):
        return "verification inputs changed"
    for key in ("base",) if base_only else ("base", "fix"):
        side = record.get(key) or {}
        if not isinstance(side, dict) or not side.get("ran") or not valid_log(store, side):
            return f"{key} verification unavailable or log changed"
        if side.get("lifecycle", {}).get("down_exit", 0) != 0:
            return f"{key} cleanup incomplete"
        for item in items:
            if item.withdrawn or item.unproven:
                continue
            observation = side.get("acs", {}).get(item.id, {})
            if missing := failed_controls(item, observation):
                return f"{key} {item.id} failed or missing controls: {', '.join(missing)}"
            if LEVEL_RANK.get(observation.get("level"), 0) < LEVEL_RANK[item.effective_required_level()]:
                return f"{key} {item.id} requires {item.effective_required_level()} proof"
    return ""


def proof_error(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> str:
    record = store.read_json("verify.json")
    items, errors = load_acs(store)
    errors.extend(verify_freeze(store, items, state.facts.get("ac_freeze")))
    if errors:
        return errors[0]
    if error := verification_error(store, state, cfg, record, items, base_only=False):
        return error
    wt = Path(state.worktree)
    if current_head(wt) != state.head_sha or is_dirty(wt):
        return "worktree no longer matches verified head"
    return ""


def gate_evidence(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    error = proof_error(store, state, cfg)
    digest = evidence_digest(store)
    verified = state.passed_gate(Step.VERIFY, head=state.head_sha)
    if error or not verified or verified.details.get("evidence_digest") != digest:
        return GateOutcome(False, (error or "verification record changed",), next_action="refresh_proof")
    issued = state.facts.get("issued_evidence", {})
    name = issued.get("file")
    if (
        not name
        or name != f"review-{issued.get('id')}.json"
        or Path(name).name != name
        or issued.get("digest") != digest
        or issued.get("head") != state.head_sha
    ):
        return GateOutcome(False, ("request evidence review via next first",), next_action="start_review")
    data = store.read_json(name)
    if seals_enforced(cfg):
        ok, reason = verify_file_seal(store, state, name)
        if not ok:
            return GateOutcome(False, (reason,))
    if (
        data.get("head") != state.head_sha
        or data.get("evidence_digest") != digest
        or data.get("kind") != "evidence"
        or data.get("review_id") != issued.get("id")
    ):
        return GateOutcome(False, ("missing or mismatched independent evidence review",))
    if data.get("verdict") == "changes_requested":
        findings = data.get("findings")
        if isinstance(findings, list) and findings:
            return GateOutcome(False, (f"Address evidence findings in {name}",), next_action="rework_fix")
    if data.get("verdict") != "approve" or data.get("findings") != []:
        return GateOutcome(False, ("Evidence review requires approval without unresolved findings",))
    return GateOutcome(True, details=approval(store, name, digest))


def approval(store: TicketStore, filename: str, digest: str) -> dict[str, Any]:
    return {
        "evidence_digest": digest,
        "review_file": filename,
        "review_hashes": {filename: sha256_file(store.path(filename))},
    }


def stale_reviews(store: TicketStore, state: TicketState, cfg: FixctlConfig, step: Step) -> bool:
    gate = state.passed_gate(step, head=state.head_sha)
    if not gate:
        return False
    hashes = gate.details.get("review_hashes")
    if not hashes:
        return True
    for name, expected in hashes.items():
        if not store.path(name).is_file() or sha256_file(store.path(name)) != expected:
            return True
        if seals_enforced(cfg) and not verify_file_seal(store, state, name)[0]:
            return True
    return step == Step.EVIDENCE and gate.details.get("evidence_digest") != evidence_digest(store)


def invalidate_stale(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> None:
    if not requires_proof(state):
        return
    invalid = set()
    verified = state.passed_gate(Step.VERIFY, head=state.head_sha)
    if verified and (
        verified.details.get("evidence_digest") != evidence_digest(store) or proof_error(store, state, cfg)
    ):
        invalid.update(("verify", "evidence"))
    if stale_reviews(store, state, cfg, Step.REVIEW):
        invalid.update(("review", "evidence"))
        state.facts["superseded_round"] = max((r.round for r in state.reviews if r.kind != "plan"), default=0)
    if stale_reviews(store, state, cfg, Step.EVIDENCE):
        invalid.add("evidence")
    if invalid:
        state.facts.pop("issued_evidence", None)
        state.gates = [g for g in state.gates if g.head != state.head_sha or g.step not in invalid]


def publication_error(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> str:
    if (state.stopped or {}).get("reason") in ("product_question", "architecture_choice"):
        return "Decision STOP is still open. Resolve and resume before publishing"
    if not requires_proof(state):
        return ""
    error = proof_error(store, state, cfg)
    if error:
        return error
    if any(stale_reviews(store, state, cfg, s) for s in (Step.REVIEW, Step.EVIDENCE)):
        return "review artifact changed"
    digest = evidence_digest(store)
    for step in (Step.VERIFY, Step.EVIDENCE):
        gate = state.passed_gate(step, head=state.head_sha)
        if not gate or gate.details.get("evidence_digest") != digest:
            return "verification or evidence review is stale"
    return ""
