"""Deterministic epistemic verdict label calculator — computed solely from gate & producer records."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fixctl.core.acceptance import AcRow, adjudicate, load_acs
from fixctl.core.config import FixctlConfig
from fixctl.core.evidence import requires_proof, runner_matches
from fixctl.core.models import RevisionTrack, Step, Verdict
from fixctl.core.state import TicketState, TicketStore

CONCLUSION_LABELS: dict[Verdict, str] = {
    Verdict.BY_DESIGN: "Not a defect: works as designed",
    Verdict.CONFIG_OR_DATA: "Not a code defect: configuration or data",
    Verdict.FIXED_ON_MAIN: "Already fixed on main",
    Verdict.DUPLICATE: "Duplicate of an existing issue",
    Verdict.WONTFIX: "Won't fix",
}


def item_hash_id(prefix: str, text: str) -> str:
    digest = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:4]
    return f"{prefix}-{digest}"


@dataclass(frozen=True)
class LabelReport:
    label: str
    criteria: dict[str, bool]
    ac_rows: tuple[AcRow, ...] = ()
    not_verified: dict[str, str] = field(default_factory=dict)  # NV-xxxx -> text
    open_points: dict[str, str] = field(default_factory=dict)  # OP-xxxx -> text
    accepted_items: tuple[str, ...] = ()
    unaccepted_blockers: tuple[str, ...] = ()
    waived_gates: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "criteria": self.criteria,
            "not_verified": self.not_verified,
            "open_points": self.open_points,
            "accepted_items": list(self.accepted_items),
            "unaccepted_blockers": list(self.unaccepted_blockers),
            "waived_gates": list(self.waived_gates),
            "ac_summary": [
                {
                    "id": r.ac.id,
                    "kind": r.ac.kind,
                    "base": r.base_status,
                    "fix": r.fix_status,
                    "level": r.measured_level,
                    "met": r.met,
                    "gaps": list(r.gaps),
                    "scenario": r.ac.scenario,
                    "injected": r.ac.injected,
                }
                for r in self.ac_rows
            ],
        }


def _revision_for_head(state: TicketState, head: str) -> dict[str, Any] | None:
    if state.active_revision:
        return state.active_revision
    if state.revisions:
        last = state.revisions[-1]
        if last.get("head_sha") == head:
            return last
    return None


def compute_label(store: TicketStore, state: TicketState, cfg: FixctlConfig | None = None) -> LabelReport:
    """Compute the honest completion label strictly from gate records and verification files."""
    if state.conclusion is not None:
        label = CONCLUSION_LABELS[state.conclusion]
        return LabelReport(label=label, criteria={})

    acs, _ = load_acs(store)
    verify = store.read_json("verify.json")
    related = store.read_json("related.json")
    ci = store.read_json("ci.json")
    summary = store.read_json("summary.json")

    head = state.head_sha
    rev = _revision_for_head(state, head)
    rev_track = RevisionTrack(str(rev.get("effective_track", "proof"))) if rev else None
    rev_baseline = str(rev.get("baseline_head", "")) if rev else ""

    # On legitimate lite/unit revisions that skip Step.VERIFY, inherit verified proof from baseline_head
    verify_valid = bool(verify) and (
        verify.get("head_sha") == head
        or (
            rev is not None
            and rev_track in (RevisionTrack.LITE, RevisionTrack.UNIT)
            and verify.get("head_sha") == rev_baseline
            and state.passed_gate(Step.FIX, head=head) is not None
        )
    )
    verify_record = verify if verify_valid else {}
    # Archived scorecards have no live worktree. For live reports check the same runner as publish.
    changed = bool(
        cfg
        and verify_record.get("input_digest")
        and requires_proof(state)
        and state.worktree
        and Path(state.worktree).is_dir()
        and not runner_matches(cfg, state, verify_record)
    )
    rows = adjudicate(store, state, acs, verify_record, inputs_changed=changed)

    active_defects = [r for r in rows if r.ac.kind == "defect" and not r.ac.withdrawn]

    c1_repro_base_and_fix = (
        bool(active_defects)
        and all(
            r.base_status == "fail" and r.fix_status == "pass" for r in active_defects if not r.ac.unproven
        )
        and bool(verify_record)
    )
    c2_all_acs_expected = bool(rows) and all(r.met for r in rows)
    c3_related_green = (related.get("head_sha") == head and bool(related.get("passed"))) or (
        state.passed_gate(Step.FIX, head=head) is not None and not related
    )
    c4_ci_green = not ci or ci.get("head_sha") != head or ci.get("status") in ("pass", "local_skipped")

    review_skipped_by_rev = rev is not None and (
        rev_track == RevisionTrack.LITE or (rev_track == RevisionTrack.UNIT and bool(rev.get("no_ai_review")))
    )
    c5_review_settled = state.passed_gate(Step.REVIEW, head=head) is not None or (
        review_skipped_by_rev and state.passed_gate(Step.REVIEW, head=rev_baseline) is not None
    )

    criteria = {
        "c1_same_repro_base_and_fix": c1_repro_base_and_fix,
        "c2_every_ac_expected": c2_all_acs_expected,
        "c3_related_tests_green": c3_related_green,
        "c4_ci_green": c4_ci_green,
        "c5_review_settled": c5_review_settled,
    }

    not_verified: dict[str, str] = {}
    for line in related.get("not_verified", []) or []:
        text = str(line).strip()
        if text:
            not_verified[item_hash_id("NV", text)] = text
    for line in related.get("preexisting_failures", []) or []:
        text = f"pre-existing failure on base and head: {line}"
        not_verified[item_hash_id("NV", text)] = text
    if ci and ci.get("head_sha") == head and ci.get("status") == "pending":
        text = "CI checks still pending on current head"
        not_verified[item_hash_id("NV", text)] = text

    open_points: dict[str, str] = {}
    for pt in summary.get("open_points", []) or []:
        text = str(pt).strip()
        if text:
            open_points[item_hash_id("OP", text)] = text

    accepted_raw = {
        str(a.get("item", "")).strip() for a in state.acceptances if str(a.get("item", "")).strip()
    }
    accepted_ci = {item.lower() for item in accepted_raw}
    waived_gates = tuple(
        sorted(
            {
                str(w.get("gate", ""))
                for w in state.waivers
                if w.get("gate") and (not w.get("head_sha") or w.get("head_sha") == head)
            }
        )
    )

    blockers = [*sorted(not_verified), *sorted(open_points)]
    for row in active_defects:
        if row.ac.injected:
            blockers.append(f"{row.ac.id} injected")
        if row.ac.unproven:
            blockers.append(f"{row.ac.id} unproven")
        if row.fix_status == "pass" and row.level_gap:
            blockers.append(f"{row.ac.id} proof_level")
    unaccepted = [key for key in blockers if key.lower() not in accepted_ci]
    unit_only_gap = any(key.endswith(" proof_level") for key in unaccepted) and all(
        row.met or (row.ac.kind == "defect" and row.measured_level == "unit" and row.only_level_gap)
        for row in rows
    )
    has_injected = any(bool(r.ac.injected) and r.met for r in active_defects)
    has_unproven = any(bool(r.ac.unproven) for r in active_defects)

    met_count = sum(1 for v in criteria.values() if v)
    if met_count == 0 or not c1_repro_base_and_fix:
        label = "Not proven"
    elif waived_gates or has_unproven or not (c3_related_green and c4_ci_green and c5_review_settled):
        label = "Partly fixed"
    elif unit_only_gap:
        label = "Unit verified (UI/API not exercised)"
    elif not c2_all_acs_expected:
        label = "Partly fixed"
    elif has_injected:
        label = "Fixed under injected condition"
    else:
        label = "Fixed"

    return LabelReport(
        label=label,
        criteria=criteria,
        ac_rows=tuple(rows),
        not_verified=not_verified,
        open_points=open_points,
        accepted_items=tuple(sorted(accepted_raw)),
        unaccepted_blockers=tuple(unaccepted),
        waived_gates=waived_gates,
    )
