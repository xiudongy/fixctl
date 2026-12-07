"""Objective ticket telemetry (`scorecard.json`) for measuring gate rework, failures, and outcomes."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from fixctl.core.label import compute_label
from fixctl.core.state import TicketStore, utc_now


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def build_scorecard(store: TicketStore) -> dict[str, Any]:
    state = store.read()
    label_report = compute_label(store, state)

    created = _parse_iso(state.created_at)
    ended = (
        _parse_iso(state.stopped["at"])
        if state.stopped and state.stopped.get("at")
        else _parse_iso(state.updated_at)
    )
    elapsed_sec = max(0, int((ended - created).total_seconds())) if created and ended else 0

    failed_gates = [{"step": g.step, "at": g.at, "reasons": g.reasons} for g in state.gates if not g.passed]
    passed_steps = [g.step for g in state.gates if g.passed]
    rework_count = max(0, len([g for g in state.gates if g.step == "fix" and g.passed]) - 1)
    code_review_rounds = max((r.round for r in state.reviews if r.kind != "plan"), default=0)

    tq = store.read_json("test-quality.json")
    tq_metrics: dict[str, Any] | None = None
    if tq:
        mut = tq.get("mutation") or {}
        mm = tq.get("micro_mutation") or {}
        tq_metrics = {
            "passed": bool(tq.get("passed")),
            "deadlocked": bool((tq.get("base") or {}).get("deadlocked")),
            "tautology": bool((tq.get("base") or {}).get("tautology")),
            "leaked_globals": len((tq.get("head") or {}).get("leaked_globals", [])),
            "mutants_killed": int(mut.get("killed", 0)),
            "mutants_survived": len(mut.get("survived", [])),
            "micro_mutants_killed": int(mm.get("killed", 0)),
            "micro_mutants_survived": len(mm.get("survived", [])),
        }

    # Measurable quality KPI: count medium+ findings surfaced in code review after plan approval
    post_plan_defects = 0
    for rev in state.reviews:
        if rev.kind == "plan":
            continue
        rdata = store.read_json(rev.file)
        for f in rdata.get("findings", []) if isinstance(rdata.get("findings"), list) else []:
            if isinstance(f, dict) and str(f.get("severity", "")).lower() in ("critical", "high", "medium"):
                post_plan_defects += 1

    card = {
        "ticket": state.ticket,
        "generated_at": utc_now(),
        "tier": state.tier.value,
        "conclusion": state.conclusion.value if state.conclusion else None,
        "label": label_report.label,
        "stopped_reason": state.stopped.get("reason") if state.stopped else None,
        "elapsed_seconds": elapsed_sec,
        "passed_steps": passed_steps,
        "failed_gate_count": len(failed_gates),
        "failed_gates": failed_gates,
        "review_rounds": max((r.round for r in state.reviews), default=0),
        "code_review_rounds": code_review_rounds,
        "first_round_pass": code_review_rounds == 1 and rework_count == 0,
        "post_plan_defects": post_plan_defects,
        "revisions": len(state.revisions) + (1 if state.active_revision else 0),
        "rework_count": rework_count,
        "l0_elimination_triggered": bool(state.facts.get("l0_elimination_triggered")),
        "drift_detected": bool(
            state.facts.get("base_drift_detected_at") or state.facts.get("publish_drift_blocked_at")
        ),
        "seals_files_count": len(state.seals.get("files") or {}),
        "seals_heads_count": len(state.seals.get("heads") or []),
        "test_quality": tq_metrics,
        "waivers": len(state.waivers),
        "acceptances": len(state.acceptances),
        "unaccepted_blockers": list(label_report.unaccepted_blockers),
    }
    store.write_json("scorecard.json", card)
    return card


def aggregate_scorecards(tickets_root: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not tickets_root.is_dir():
        return rows
    for tdir in sorted(tickets_root.iterdir()):
        if not (tdir / "state.json").is_file():
            continue
        sc_path = tdir / "scorecard.json"
        if sc_path.is_file():
            try:
                rows.append(json.loads(sc_path.read_text(encoding="utf-8")))
                continue
            except (OSError, ValueError):
                pass
        rows.append(build_scorecard(TicketStore(tdir.name, tickets_root)))
    return rows
