"""Deterministic epistemic verdict label calculator — computed solely from gate & producer records."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from fixctl.core.acceptance import AcRow, adjudicate, load_acs
from fixctl.core.config import FixctlConfig
from fixctl.core.decision import Decision, decide, observe, recorded
from fixctl.core.models import Step, Verdict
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


def compute_label(
    store: TicketStore,
    state: TicketState,
    cfg: FixctlConfig | None = None,
    *,
    decision: Decision | None = None,
) -> LabelReport:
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
    if decision is None:
        decision = decide(observe(store, state, cfg) if cfg else recorded(state))
    verify_record = verify if verify.get("head_sha") == head else {}
    rows = adjudicate(store, state, acs, verify_record, inputs_changed=Step.VERIFY in decision.invalid)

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

    c5_review_settled = Step.REVIEW in decision.passed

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

    if not c1_repro_base_and_fix:
        label = "Not proven"
    elif unit_only_gap and not waived_gates and not has_unproven and c3_related_green and c4_ci_green:
        label = "Unit verified (UI/API not exercised)"
    elif waived_gates or has_unproven or not all(criteria.values()) or decision.missing(Step.PUBLISH):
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
