"""Objective ticket telemetry (`scorecard.json`) for measuring gate rework, failures, and outcomes."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig
from fixctl.core.decision import decide, live_state, observe, recorded
from fixctl.core.label import compute_label
from fixctl.core.models import ReviewKind, Step
from fixctl.core.performance import timings, token_usage
from fixctl.core.state import TicketState, TicketStore, utc_now


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


@contextlib.contextmanager
def reporting_transaction(store: TicketStore) -> Iterator[TicketState]:
    """Only materialize terminal snapshots after a successful state commit and unlock."""
    with store.transaction() as state:
        before = state.stopped
        yield state
    if state.stopped and state.stopped != before:
        save_scorecard(store)


def record_delivery(state: TicketState) -> None:
    head_rec = state.head_sha if state.conclusion is None else None
    reworks = int(state.facts.get("fix_reworks", 0))
    rounds = {r.round for r in state.reviews if r.kind != ReviewKind.PLAN.value}
    prior = next((g for g in state.gates[:-1] if g.step == "publish" and g.passed), None)
    if prior:
        state.facts.setdefault("first_delivery", {"at": prior.at, "reworks": None, "first_round_pass": None})
    state.facts.setdefault(
        "first_delivery",
        {
            "at": state.gates[-1].at,
            "reworks": reworks,
            "first_round_pass": rounds == {1}
            and reworks == 0
            and state.passed_gate(Step.REVIEW, head=head_rec) is not None,
        },
    )


def save_scorecard(store: TicketStore) -> None:
    # Reporting must never turn an already completed external write into a retry.
    with contextlib.suppress(Exception):
        store.write_json("scorecard.json", build_scorecard(store))


def build_scorecard(
    store: TicketStore, *, timeline: bool = False, cfg: FixctlConfig | None = None
) -> dict[str, Any]:
    state = live_state(store) if cfg else store.read()
    decision = decide(observe(store, state, cfg) if cfg else recorded(state))
    label_report = compute_label(store, state, cfg, decision=decision)

    created = _parse_iso(state.created_at)
    ended = (
        _parse_iso(state.stopped["at"])
        if state.stopped and state.stopped.get("at")
        else _parse_iso(state.updated_at)
    )
    elapsed_sec = max(0, int((ended - created).total_seconds())) if created and ended else 0

    failed_gates = [{"step": g.step, "at": g.at, "reasons": g.reasons} for g in state.gates if not g.passed]
    events = state.facts.get("delivery_events", [])
    rework_count = max(
        int(state.facts.get("fix_reworks", 0)), sum(e["action"] == "rework_fix" for e in events)
    )
    published = next((g for g in state.gates if g.step == "publish" and g.passed), None)
    first = state.facts.get("first_delivery", {})
    finished = _parse_iso(first.get("at") or (published.at if published else ""))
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

    # Gate intervals include orchestration and waits. Never label them as model-active time.
    previous = created
    intervals = []
    for event in events:
        at = _parse_iso(event["at"])
        if previous and at and previous.tzinfo == at.tzinfo and at >= previous:
            intervals.append({**event, "since_previous_seconds": int((at - previous).total_seconds())})
        else:
            intervals.append({**event, "since_previous_seconds": None})
        previous = at
    draft = store.read_json("draft.json")
    if draft:
        draft["current"] = draft.get("head_sha") == state.head_sha and not published
    card = {
        "ticket": state.ticket,
        "generated_at": utc_now(),
        "schema": 2,
        "created_at": state.created_at,
        "cost": state.facts.get("cost"),
        "verifier": state.facts.get("verifier"),
        "first_published_at": finished.isoformat() if finished else None,
        "engineering_seconds": max(0, int((finished - created).total_seconds()))
        if finished and created
        else None,
        "first_delivery_reworks": first.get("reworks"),
        "usage": token_usage(store),
        "oracle_version": state.facts.get("oracle_version", 1),
        "draft": draft or None,
        "capacity_exceeded": bool(state.facts.get("capacity_exceeded")),
        **timings(store, timeline),
        **({"events": intervals, "pauses": state.facts.get("pauses", [])} if timeline else {}),
        "ac_total": sum(not row.ac.withdrawn for row in label_report.ac_rows),
        "ac_met": sum(row.met and not row.ac.withdrawn for row in label_report.ac_rows),
        "review_reasons": state.review_reasons,
        "human_decisions": len(state.decisions) + len(state.acceptances) + len(state.waivers),
        "conclusion": state.conclusion.value if state.conclusion else None,
        "label": label_report.label,
        "stopped_reason": state.stopped.get("reason") if state.stopped else None,
        "elapsed_seconds": elapsed_sec,
        "passed_steps": list(decision.passed),
        "failed_gate_count": len(failed_gates),
        "failed_gates": failed_gates,
        "review_rounds": max((r.round for r in state.reviews), default=0),
        "code_review_rounds": code_review_rounds,
        "first_round_pass": first.get(
            "first_round_pass",
            bool(
                published
                and code_review_rounds == 1
                and not rework_count
                and any(g.step == "review" and g.passed and g.head == published.head for g in state.gates)
            ),
        ),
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
    return card


def aggregate_scorecards(
    tickets_root: Path, *, last: int | None = None, timeline: bool = False, cfg: FixctlConfig | None = None
) -> list[dict[str, Any]]:
    # The cache is an export for external readers. Evidence can change without a state write.
    if not tickets_root.is_dir():
        return []
    stores = [
        TicketStore(d.name, tickets_root)
        for d in sorted(tickets_root.iterdir())
        if (d / "state.json").is_file()
    ]
    if last is not None:
        if last <= 0:
            raise ValueError("--last must be positive")
        stores = sorted(stores, key=lambda st: st.read().created_at, reverse=True)[:last]
    return [build_scorecard(st, timeline=timeline, cfg=cfg) for st in stores]


def cohorts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Descriptive first-delivery times. Never combine different verifier schedules."""
    from math import ceil
    from statistics import median

    keys = ("verifier", "cost")
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in rows:
        key = tuple(row.get(k) or "unknown" for k in keys)
        groups.setdefault(key, []).append(row)
    result = []
    for key, group in sorted(groups.items()):
        values = sorted(r["engineering_seconds"] for r in group if r["engineering_seconds"] is not None)
        result.append(
            {
                **dict(zip(keys, key, strict=True)),
                "total": len(group),
                "completed": len(values),
                "p50_seconds": median(values) if values else None,
                "p90_seconds": values[ceil(len(values) * 0.9) - 1] if values else None,
            }
        )
    return result
