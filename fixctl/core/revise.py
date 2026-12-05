"""Incremental post-publish revisions (`fixctl revise`) with hard/soft risk floor enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig
from fixctl.core.git_ops import changed_files, diff_patch_lines, is_production_file
from fixctl.core.models import TRACK_RANK, RevisionTrack
from fixctl.core.risk import BUILTIN_RISK_PATTERNS, CONTRACT_PATH_RE, MIGRATION_PATH_RE

SOFT_FLOOR_PATTERNS = frozenset(
    {"auth_permission", "money_billing", "concurrency_lock", "destructive_delete"}
)


@dataclass(frozen=True)
class RevisionAssessment:
    baseline_head: str
    head: str
    changed_files: tuple[str, ...]
    prod_files: tuple[str, ...]
    test_only: bool
    new_packages: tuple[str, ...]
    hard_floor_reasons: tuple[str, ...]
    soft_floor_reasons: tuple[str, ...]
    effective_track: RevisionTrack

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_head": self.baseline_head,
            "head": self.head,
            "changed_files": list(self.changed_files),
            "prod_files": list(self.prod_files),
            "test_only": self.test_only,
            "new_packages": list(self.new_packages),
            "hard_floor_reasons": list(self.hard_floor_reasons),
            "soft_floor_reasons": list(self.soft_floor_reasons),
            "effective_track": self.effective_track.value,
        }


def assess_revision_delta(
    worktree: Path,
    baseline_head: str,
    head: str,
    baseline_packages: set[str],
    cfg: FixctlConfig,
    *,
    requested_track: RevisionTrack = RevisionTrack.PROOF,
    human_no_proof: bool = False,
    escalated: bool = False,
    guard_broken: bool = False,
) -> RevisionAssessment:
    """Compute effective incremental verification track (`lite|unit|proof|full`) from `baseline_head..head`."""
    files = changed_files(worktree, baseline_head, head)
    prod_files: list[str] = []
    touched_packages: set[str] = set()
    hard_reasons: list[str] = []
    soft_reasons: list[str] = []

    for f in files:
        pkg = cfg.package_for_file(f)
        if is_production_file(f, pkg.test_globs):
            prod_files.append(f)
            touched_packages.add(pkg.name)
            if MIGRATION_PATH_RE.search(f):
                hard_reasons.append(f"schema/migration modified: {f}")
            if CONTRACT_PATH_RE.search(f):
                soft_reasons.append(f"contract modified: {f}")
            lines = diff_patch_lines(worktree, baseline_head, head, f)
            haystack = f + "\n" + "\n".join(lines)
            for pname in SOFT_FLOOR_PATTERNS:
                if BUILTIN_RISK_PATTERNS[pname].search(haystack):
                    soft_reasons.append(f"risk pattern {pname} in {f}")

    new_packages = sorted(touched_packages - baseline_packages) if baseline_packages else []
    if new_packages:
        hard_reasons.append(f"new package(s) outside baseline: {', '.join(new_packages)}")
    if guard_broken:
        hard_reasons.append("existing guard AC broke on revision head")
    if escalated:
        hard_reasons.append("explicitly escalated to full")

    test_only = len(prod_files) == 0

    # Determine floor track
    if hard_reasons:
        floor = RevisionTrack.FULL
    elif test_only:
        floor = RevisionTrack.LITE
    elif soft_reasons and not human_no_proof:
        floor = RevisionTrack.PROOF
    elif human_no_proof:
        floor = RevisionTrack.UNIT
    else:
        floor = RevisionTrack.UNIT

    effective = requested_track if TRACK_RANK[requested_track] >= TRACK_RANK[floor] else floor
    if hard_reasons:
        effective = RevisionTrack.FULL
    elif human_no_proof and not hard_reasons and effective == RevisionTrack.PROOF:
        effective = RevisionTrack.UNIT

    return RevisionAssessment(
        baseline_head=baseline_head,
        head=head,
        changed_files=tuple(files),
        prod_files=tuple(prod_files),
        test_only=test_only,
        new_packages=tuple(new_packages),
        hard_floor_reasons=tuple(hard_reasons),
        soft_floor_reasons=tuple(soft_reasons),
        effective_track=effective,
    )


def can_reuse_base_proof(
    prior_verify: dict[str, Any],
    *,
    base_sha: str,
    scripts_digest: str,
    defect_digest: str,
) -> bool:
    """Return True if a prior passed `verify.json` base-side evidence can be reused verbatim."""
    if not prior_verify:
        return False
    base_side = prior_verify.get("base")
    if not isinstance(base_side, dict) or not base_side.get("ran"):
        return False
    return (
        prior_verify.get("base_sha") == base_sha
        and prior_verify.get("scripts_digest") == scripts_digest
        and prior_verify.get("defect_digest") == defect_digest
    )
