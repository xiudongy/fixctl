"""Deterministic state machine (`next`, `done`, `resume`, `revise`) for fixctl."""

from __future__ import annotations

import difflib
import hashlib
import os
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig, strip_dot_slash
from fixctl.core.context_pack import build_context_pack
from fixctl.core.gates import GATES, merge_tier, plan_review_required, required_review_kinds
from fixctl.core.git_ops import (
    changed_files,
    current_head,
    file_exists_at_sha,
    is_dirty,
    lines_touched_near,
    resolve_ref,
    run_git,
)
from fixctl.core.harvest import collect_harvest, promote_checklists
from fixctl.core.models import (
    HEAD_BOUND,
    STEP_ACTORS,
    GateOutcome,
    NextInstruction,
    ReviewKind,
    RevisionSource,
    RevisionTrack,
    Step,
    StopReason,
    Tier,
    Verdict,
)
from fixctl.core.revise import assess_revision_delta
from fixctl.core.scorecard import build_scorecard
from fixctl.core.state import GateRecord, ReviewIssue, TicketState, TicketStore, utc_now

T0_STEPS: tuple[Step, ...] = (Step.INTAKE, Step.REPRO, Step.REVIEW, Step.PUBLISH)
CODE_STEPS: tuple[Step, ...] = (
    Step.INTAKE,
    Step.REPRO,
    Step.DIAGNOSE,
    Step.SCOPE,
    Step.FIX,
    Step.REVIEW,
    Step.VERIFY,
    Step.PUBLISH,
)

RESULT_FILES: dict[Step, str] = {
    Step.INTAKE: "preflight.json",
    Step.REPRO: "ac.json",
    Step.DIAGNOSE: "diagnosis.json",
    Step.SCOPE: "scope.json",
    Step.FIX: "risk.json",
    Step.REVIEW: "dispositions.json",
    Step.VERIFY: "verify.json",
    Step.PUBLISH: "published.json",
}

ROLE_PROFILES: dict[str, str] = {
    "main": "main model=inherit effort=medium",
    "reproducer": "fixctl-reproducer model=inherit effort=medium",
    "diagnoser": "fixctl-diagnoser model=inherit effort=high",
    "scanner": "fixctl-scanner model=inherit effort=medium",
    "fixer": "fixctl-fixer model=inherit effort=high",
    "reviewer": "fixctl-reviewer model=inherit effort=high",
    "script": "script",
    "harvester": "fixctl-harvester model=inherit effort=low",
}


def steps_for_state(state: TicketState) -> tuple[Step, ...]:
    if state.tier == Tier.T0:
        if state.conclusion in (Verdict.DUPLICATE, Verdict.WONTFIX):
            return (Step.INTAKE, Step.PUBLISH)
        return T0_STEPS
    if state.active_revision:
        track = RevisionTrack(str(state.active_revision.get("effective_track", "proof")))
        if track == RevisionTrack.FULL:
            return (Step.SCOPE, Step.FIX, Step.REVIEW, Step.VERIFY, Step.PUBLISH)
        if track == RevisionTrack.LITE:
            return (Step.FIX, Step.PUBLISH)
        if track == RevisionTrack.UNIT:
            if state.active_revision.get("no_ai_review"):
                return (Step.FIX, Step.PUBLISH)
            return (Step.FIX, Step.REVIEW, Step.PUBLISH)
        return (Step.FIX, Step.REVIEW, Step.VERIFY, Step.PUBLISH)
    return CODE_STEPS


def missing_prerequisites(state: TicketState, target: Step) -> list[str]:
    """Return any steps preceding `target` in `steps_for_state(state)` that have not passed."""
    steps = steps_for_state(state)
    if target not in steps:
        return [f"step `{target.value}` is not part of active pipeline {[s.value for s in steps]}"]
    missing: list[str] = []
    idx = steps.index(target)
    for prev in steps[:idx]:
        head_req = state.head_sha if prev in HEAD_BOUND and state.tier != Tier.T0 else None
        if state.passed_gate(prev, head=head_req) is None:
            missing.append(prev.value)
    return missing


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _skill_step_file(step: Step) -> str:
    return f"steps/{step.value}.md"


def _sync_worktree_head(state: TicketState) -> None:
    if state.worktree and Path(state.worktree).is_dir():
        head = current_head(Path(state.worktree))
        if head and head != state.base_sha:
            state.head_sha = head


def _check_base_drift(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> bool:
    """Before the first fix commit, check if default branch moved over cited diagnosis/scope lines.
    Syncs the worktree cleanly to `latest_ref` and surgically reopens only affected steps."""
    if state.tier == Tier.T0 or (state.head_sha and state.head_sha != state.base_sha):
        return False
    latest_ref = resolve_ref(cfg.repo_root, f"origin/{cfg.default_branch}") or resolve_ref(
        cfg.repo_root, cfg.default_branch
    )
    if not latest_ref or latest_ref == state.base_sha:
        return False

    diag_sites: list[tuple[str, int]] = []
    scope_sites: list[tuple[str, int]] = []
    new_file_sites: list[str] = []
    diag = store.read_json("diagnosis.json")
    raw_fwd = diag.get("first_wrong_decision")
    fwd: dict[str, Any] = raw_fwd if isinstance(raw_fwd, dict) else {}
    if fwd.get("file") and str(fwd.get("line", "")).isdigit():
        diag_sites.append((strip_dot_slash(str(fwd["file"])), int(fwd["line"])))
    scope = store.read_json("scope.json")
    raw_plan = scope.get("fix_plan")
    for site in raw_plan if isinstance(raw_plan, list) else []:
        if not isinstance(site, dict) or not site.get("file"):
            continue
        norm_f = strip_dot_slash(str(site["file"]))
        if site.get("new_file") is True:
            new_file_sites.append(norm_f)
        elif str(site.get("line", "")).isdigit():
            scope_sites.append((norm_f, int(site["line"])))

    diag_drifted = any(
        lines_touched_near(cfg.repo_root, state.base_sha, latest_ref, f, ln, radius=10)
        for f, ln in diag_sites
    )
    scope_drifted = any(
        lines_touched_near(cfg.repo_root, state.base_sha, latest_ref, f, ln, radius=10)
        for f, ln in scope_sites
    ) or any(file_exists_at_sha(cfg.repo_root, latest_ref, nf) for nf in new_file_sites)
    upstream_files = {strip_dot_slash(f) for f in changed_files(cfg.repo_root, state.base_sha, latest_ref)}
    ac_data = store.read_json("ac.json")
    ac_targets = {
        strip_dot_slash(str(f).strip())
        for item in (ac_data.get("items") or [])
        if isinstance(item, dict)
        for f in (item.get("target_files") or [])
        if str(f).strip()
    }
    repro_drifted = bool(ac_targets and (ac_targets & upstream_files))
    if not (diag_drifted or scope_drifted or repro_drifted):
        return False

    wt = Path(state.worktree) if state.worktree else None
    if wt and wt.is_dir():
        if is_dirty(wt) or current_head(wt) != state.base_sha:
            state.stop(
                StopReason.BLOCKED,
                f"Base branch drifted to {latest_ref[:10]} while worktree has local changes; reconcile manually.",
            )
            return True
        reset = run_git(wt, "reset", "--hard", latest_ref)
        if reset.code != 0:
            state.stop(
                StopReason.BLOCKED, f"Failed to advance ticket worktree on base drift: {reset.stderr.strip()}"
            )
            return True

    # Surgically reopen only the steps whose cited files actually drifted on base.
    reopen_steps: set[str] = set()
    if scope_drifted or diag_drifted:
        reopen_steps.add(Step.SCOPE.value)
    if diag_drifted:
        reopen_steps.add(Step.DIAGNOSE.value)
    if repro_drifted or (not ac_targets and diag_drifted):
        reopen_steps.add(Step.REPRO.value)
        state.facts.pop("ac_freeze", None)

    # Invalidate stale pre-drift plan reviews & archive their artifacts whenever SCOPE is reopened
    # so neither `compute_next` nor `gate_scope` can reuse a pre-drift `review-P1-plan.json`!
    if Step.SCOPE.value in reopen_steps:
        stale_plans = [r.to_dict() for r in state.reviews if r.kind == ReviewKind.PLAN.value]
        if stale_plans:
            state.facts.setdefault("superseded_plan_reviews", []).extend(stale_plans)
        sup_dir = store.path("superseded")
        for r in list(state.reviews):
            if r.kind == ReviewKind.PLAN.value:
                rf = store.path(r.file)
                if rf.is_file():
                    sup_dir.mkdir(parents=True, exist_ok=True)
                    rf.replace(sup_dir / f"drift-{latest_ref[:10]}-{rf.name}")
                for aux in (store.path(f"scope-P{r.round}.json"), store.path(f"plan-delta-P{r.round}.md")):
                    if aux.is_file():
                        sup_dir.mkdir(parents=True, exist_ok=True)
                        aux.replace(sup_dir / f"drift-{latest_ref[:10]}-{aux.name}")
        state.reviews = [r for r in state.reviews if r.kind != ReviewKind.PLAN.value]
        state.facts.pop("plan_rejected_digest", None)
        if store.path("scope.json").is_file():
            state.facts["scope_drift_digest"] = _file_sha(store.path("scope.json"))

    state.base_sha = latest_ref
    state.head_sha = latest_ref
    state.facts["base_drift_detected_at"] = utc_now()
    state.facts["base_drift_reopened"] = sorted(reopen_steps)
    state.gates = [g for g in state.gates if g.step not in reopen_steps]
    return True


def _write_plan_delta(store: TicketStore, cur_round: int, prev_review: ReviewIssue | None) -> str:
    """Write a compact delta pack for plan review round 2+ (`scope.json` diff + open findings only)."""
    cur_text = store.path("scope.json").read_text(encoding="utf-8", errors="replace").splitlines()
    prev_snap = store.path(f"scope-P{cur_round - 1}.json")
    prev_text = prev_snap.read_text(encoding="utf-8", errors="replace").splitlines() if prev_snap.is_file() else []
    diff_lines = list(
        difflib.unified_diff(
            prev_text,
            cur_text,
            fromfile=f"scope-P{cur_round - 1}.json",
            tofile="scope.json",
            n=2,
            lineterm="",
        )
    )
    lines = [
        f"# Plan Delta Pack (P{cur_round}-plan)",
        "",
        "> Review ONLY the changes since the previous plan round and verify open findings are resolved.",
        "",
    ]
    if prev_review is not None:
        prev_data = store.read_json(prev_review.file)
        open_f = [
            f
            for f in (prev_data.get("findings") or [])
            if isinstance(f, dict) and str(f.get("severity", "")).lower() != "note"
        ]
        if open_f:
            lines.append(f"## Open Findings from {prev_review.id}")
            for f in open_f:
                lines.append(
                    f"- [{f.get('severity')}] `{f.get('id', '?')}`: {f.get('title', '')} — {str(f.get('detail', ''))[:240]}"
                )
            lines.append("")
    lines.append("## Scope Diff")
    lines.append("```diff")
    lines.extend(diff_lines[:250] if diff_lines else ["(no textual diff captured; read scope.json)"])
    lines.append("```")
    out = store.path(f"plan-delta-P{cur_round}.md")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(out)


def _ensure_plan_review_issue(store: TicketStore, state: TicketState) -> ReviewIssue:
    existing = [r for r in state.reviews if r.kind == ReviewKind.PLAN.value]
    if existing:
        latest = existing[-1]
        if not store.path(latest.file).is_file():
            return latest
        data = store.read_json(latest.file)
        if data.get("verdict") == "approve":
            return latest
    rnd = len(existing) + 1
    rid = f"P{rnd}-plan"
    issue = ReviewIssue(
        id=rid,
        kind=ReviewKind.PLAN.value,
        round=rnd,
        head=None,
        file=f"review-{rid}.json",
        issued_at=utc_now(),
    )
    state.reviews.append(issue)
    return issue


def _ensure_code_review_issues(
    store: TicketStore, state: TicketState, cfg: FixctlConfig
) -> list[ReviewIssue]:
    kinds = required_review_kinds(cfg, state)
    head = None if state.tier == Tier.T0 else state.head_sha
    existing = [r for r in state.reviews if r.head == head and r.kind in {k.value for k in kinds}]
    if existing:
        cur_round = max(r.round for r in existing)
        cur = [r for r in existing if r.round == cur_round]
        if {r.kind for r in cur} == {k.value for k in kinds}:
            return cur

    next_round = max((r.round for r in state.reviews if r.kind != ReviewKind.PLAN.value), default=0) + 1
    issued: list[ReviewIssue] = []
    for k in kinds:
        rid = f"R{next_round}-{k.value}"
        rev = ReviewIssue(
            id=rid,
            kind=k.value,
            round=next_round,
            head=head,
            file=f"review-{rid}.json",
            issued_at=utc_now(),
        )
        state.reviews.append(rev)
        issued.append(rev)
    return issued


def compute_next(store: TicketStore, cfg: FixctlConfig) -> NextInstruction:
    """Determine the exact next step, actor, brief, or STOP instruction."""
    if not store.exists():
        return NextInstruction(
            kind="ERROR",
            detail=f"Ticket {store.ticket} does not exist. Run `fixctl intake {store.ticket}` first.",
        )

    with store.transaction() as state:
        run_id = os.environ.get("FIXCTL_RUN") or os.environ.get("CLAUDE_SESSION_ID") or ""
        if run_id and state.run is None:
            state.run = {"id": run_id, "claimed_at": utc_now()}

        if state.stopped:
            reason = StopReason(str(state.stopped.get("reason", "blocked")))
            brief = ""
            if reason == StopReason.DONE and not store.path("harvest.json").is_file():
                brief = (
                    f"ticket {state.ticket}; ticket dir {store.dir}; "
                    f"read facts.md, decisions.md and state.json; write {store.path('harvest.json')}"
                )
            return NextInstruction(
                kind="STOP",
                tier=state.tier,
                stop_reason=reason,
                detail=str(state.stopped.get("detail", "")),
                brief=brief,
            )

        _check_base_drift(store, state, cfg)
        if state.stopped:
            return NextInstruction(
                kind="STOP",
                tier=state.tier,
                stop_reason=StopReason(str(state.stopped.get("reason", "blocked"))),
                detail=str(state.stopped.get("detail", "")),
            )
        _sync_worktree_head(state)

        if store.path("diagnosis-wrong.json").is_file() and not state.facts.get("diagnosis_wrong_handled"):
            state.facts["diagnosis_wrong_handled"] = utc_now()
            state.gates = [
                g
                for g in state.gates
                if g.step not in (Step.DIAGNOSE.value, Step.SCOPE.value, Step.FIX.value)
            ]

        for step in steps_for_state(state):
            head_req = state.head_sha if step in HEAD_BOUND and state.tier != Tier.T0 else None
            if state.passed_gate(step, head=head_req) is not None:
                continue

            actor = STEP_ACTORS[step]
            action = ""
            review_id = ""
            parallel_tasks: tuple[dict[str, Any], ...] = ()
            use_delta_model = False
            primary_review_kind = ""
            result_file = str(store.path(RESULT_FILES[step]))
            brief = (
                f"ticket {state.ticket}; ticket dir {store.dir}; "
                f"worktree {state.worktree}; base {state.base_sha}; "
                + (f"head {state.head_sha}; " if state.head_sha else "")
                + f"read facts.md first if present; write {result_file}"
            )

            # Warm combined diagnose+scope option (100% backwards-compatible: keeps both gates)
            if step == Step.DIAGNOSE and cfg.governance.combine_diagnose_scope:
                brief += (
                    f"; combined warm mode: after root cause and `fixctl scan {state.ticket}`, "
                    f"also write concise {store.path('scope.json')} (<= {cfg.governance.scope_max_bytes} bytes)"
                )

            # Enrich fixer brief with deterministic 2-hop context pack + matched domain checklists
            if step == Step.FIX and state.worktree and Path(state.worktree).is_dir():
                try:
                    pack_info = build_context_pack(
                        store,
                        state,
                        cfg,
                        out_md="context-pack-fix.md",
                        out_json="context-pack-fix.json",
                        include_blind_safe_only=False,
                    )
                    brief += f"; read context pack {pack_info['markdown_file']}"
                except Exception:
                    pass

            # Scope plan review sub-phase
            if step == Step.SCOPE and store.path("scope.json").is_file() and plan_review_required(cfg, state, store):
                completed_plan_revs = [
                    r
                    for r in state.reviews
                    if r.kind == ReviewKind.PLAN.value and store.path(r.file).is_file()
                ]
                # Enforce `max_plan_rechecks` BEFORE asking for another scope rewrite so rejected P2 stops immediately!
                if len(completed_plan_revs) >= cfg.governance.max_plan_rechecks and (
                    store.read_json(completed_plan_revs[-1].file).get("verdict") != "approve"
                ):
                    state.stop(
                        StopReason.PLAN_REVIEW_LIMIT,
                        f"Plan review limit ({cfg.governance.max_plan_rechecks}) reached; human guidance needed.",
                    )
                    build_scorecard(store)
                    return NextInstruction(
                        kind="STOP",
                        tier=state.tier,
                        stop_reason=StopReason.PLAN_REVIEW_LIMIT,
                        detail=str(state.stopped["detail"]) if state.stopped else "",
                    )
                scope_digest = _file_sha(store.path("scope.json"))
                rejected_digest = str(state.facts.get("plan_rejected_digest", ""))
                drift_digest = str(state.facts.get("scope_drift_digest", ""))
                if (rejected_digest and scope_digest == rejected_digest) or (
                    drift_digest and scope_digest == drift_digest
                ):
                    # Wait for scanner/fixer to update scope.json before starting another plan review
                    action = "correct_plan"
                    actor = "scanner"
                    reason_hint = (
                        "refresh citations against new base_sha"
                        if (drift_digest and scope_digest == drift_digest)
                        else "address open plan review findings"
                    )
                    brief = (
                        f"ticket {state.ticket}; ticket dir {store.dir}; "
                        f"update {store.path('scope.json')} to {reason_hint}"
                    )
                else:
                    issue = _ensure_plan_review_issue(store, state)
                    # Snapshot scope.json for delta diffing on any subsequent plan round
                    snap_path = store.path(f"scope-P{issue.round}.json")
                    if not snap_path.is_file():
                        snap_path.write_bytes(store.path("scope.json").read_bytes())
                    actor = "reviewer"
                    action = "review_plan"
                    review_id = issue.id
                    result_file = str(store.path(issue.file))
                    if issue.round > 1:
                        prev_rev = completed_plan_revs[-1] if completed_plan_revs else None
                        delta_file = _write_plan_delta(store, issue.round, prev_rev)
                        use_delta_model = True
                        brief = (
                            f"ticket {state.ticket}; ticket dir {store.dir}; review {issue.id} (delta plan); "
                            f"read plan delta {delta_file} (only changed scope + open findings); "
                            f"do not read facts.md; write {result_file}"
                        )
                    else:
                        brief = (
                            f"ticket {state.ticket}; ticket dir {store.dir}; review {issue.id}; "
                            f"independently review {store.path('scope.json')} against {store.path('diagnosis.json')}; "
                            f"do not read facts.md; write {result_file}"
                        )

            elif step == Step.REVIEW:
                code_rounds = {r.round for r in state.reviews if r.kind != ReviewKind.PLAN.value}
                if len(code_rounds) > cfg.governance.max_review_rounds:
                    state.stop(
                        StopReason.GATE_STUCK,
                        f"Review round limit ({cfg.governance.max_review_rounds}) exceeded.",
                    )
                    build_scorecard(store)
                    return NextInstruction(
                        kind="STOP",
                        tier=state.tier,
                        stop_reason=StopReason.GATE_STUCK,
                        detail=str(state.stopped["detail"]) if state.stopped else "",
                    )
                issues = _ensure_code_review_issues(store, state, cfg)
                pending = [i for i in issues if not store.path(i.file).is_file()]
                if pending:
                    cur_round = pending[0].round
                    prev_heads = [
                        r.head
                        for r in state.reviews
                        if r.kind != ReviewKind.PLAN.value
                        and r.round < cur_round
                        and r.head
                        and r.head != state.head_sha
                    ]
                    prev_head = prev_heads[-1] if prev_heads else ""
                    pack_note = ""
                    delta_mode = "full"
                    if state.tier != Tier.T0 and state.worktree and Path(state.worktree).is_dir():
                        try:
                            rpack = build_context_pack(
                                store,
                                state,
                                cfg,
                                prev_head=prev_head,
                                out_md=f"context-pack-R{cur_round}.md",
                                out_json=f"context-pack-R{cur_round}.json",
                                include_blind_safe_only=True,
                            )
                            delta_mode = str(rpack.get("delta_mode", "full"))
                            pack_note = (
                                f"; mode {delta_mode}; start from navigation pack {rpack['markdown_file']}"
                            )
                            if prev_head:
                                pack_note += f" (delta {prev_head[:10]}..{state.head_sha[:10]})"
                        except Exception:
                            pass

                    use_delta_model = delta_mode == "delta"

                    def _review_brief(item: ReviewIssue, note: str = pack_note) -> str:
                        return (
                            f"ticket {state.ticket}; ticket dir {store.dir}; review {item.id} ({item.kind}); "
                            f"worktree {state.worktree}; base {state.base_sha}; head {state.head_sha}"
                            f"{note}; do not read fixer reasoning or facts.md; write {store.path(item.file)}"
                        )

                    target = pending[0]
                    actor = "reviewer"
                    action = "review_code"
                    review_id = target.id
                    result_file = str(store.path(target.file))
                    brief = _review_brief(target)
                    primary_review_kind = target.kind
                    if cfg.governance.parallel_reviews and len(pending) > 1:
                        parallel_tasks = tuple(
                            {
                                "review_id": item.id,
                                "kind": item.kind,
                                "actor": "reviewer",
                                "result_file": str(store.path(item.file)),
                                "brief": _review_brief(item),
                                "agent_line": cfg.models.for_role(
                                    "reviewer", delta=use_delta_model, review_kind=item.kind
                                ),
                            }
                            for item in pending
                        )
                else:
                    actor = "main"
                    cur_round = issues[0].round if issues else 1
                    result_file = str(store.path(f"dispositions-{cur_round}.json"))
                    action = "record_dispositions"
                    brief = (
                        f"ticket {state.ticket}; ticket dir {store.dir}; "
                        f"read review files {[i.file for i in issues]} and write dispositions to {result_file}"
                    )

            elif step == Step.VERIFY:
                brief = (
                    f"Run `fixctl verify {state.ticket}` (auto-passes the verify gate when all ACs match)."
                )

            elif step == Step.PUBLISH:
                brief = (
                    f"Run `fixctl publish {state.ticket}` "
                    f"(renders with privacy scan, publishes PR/comment, and auto-passes the publish gate)."
                )

            return NextInstruction(
                kind="STEP",
                step=step,
                actor=actor,
                tier=state.tier,
                step_file=_skill_step_file(step),
                result_file=result_file,
                brief=brief,
                agent_line=cfg.models.for_role(
                    actor,
                    delta=use_delta_model,
                    review_kind=primary_review_kind,
                ),
                review_id=review_id,
                action=action,
                parallel_tasks=parallel_tasks,
            )

        state.stop(StopReason.DONE, "All verification gates passed and publish is complete.")
        if state.active_revision:
            closed = dict(state.active_revision)
            closed["completed_at"] = utc_now()
            closed["head_sha"] = state.head_sha
            state.revisions.append(closed)
            state.active_revision = None
        build_scorecard(store)
        return NextInstruction(
            kind="STOP",
            tier=state.tier,
            stop_reason=StopReason.DONE,
            detail="Publish complete.",
            brief=(
                f"ticket {state.ticket}; ticket dir {store.dir}; "
                f"read facts.md, decisions.md and state.json; write {store.path('harvest.json')}"
            ),
        )


def run_lint_gate(store: TicketStore, step: Step, cfg: FixctlConfig) -> GateOutcome:
    """Read-only dry-run gate precheck (zero `state.json` mutation, zero failure counter increment)."""
    state = store.read()
    _sync_worktree_head(state)
    missing = missing_prerequisites(state, step)
    if missing:
        return GateOutcome(
            passed=False,
            reasons=(f"prerequisite step(s) not passed: {', '.join(missing)}",),
        )
    return GATES[step](store, state, cfg)


def run_done_gate(
    store: TicketStore,
    step: Step,
    cfg: FixctlConfig,
    *,
    idempotent: bool = True,
) -> GateOutcome:
    """Execute the gate for `step`, enforce ordering prerequisites, update `state.json`, and manage budgets."""
    gate_fn = GATES[step]
    run_post_publish_harvest = False
    with store.transaction() as state:
        _sync_worktree_head(state)

        head_rec = state.head_sha if step in HEAD_BOUND and state.tier != Tier.T0 else None
        if (
            idempotent
            and step in (Step.INTAKE, Step.VERIFY, Step.PUBLISH)
            and state.passed_gate(step, head=head_rec) is not None
        ):
            return GateOutcome(passed=True, details={"already_passed": True})

        # Enforce strict pipeline ordering: cannot skip prerequisite steps
        missing = missing_prerequisites(state, step)
        if missing:
            return GateOutcome(
                passed=False,
                reasons=(
                    f"cannot pass `{step.value}` out of order; prerequisite step(s) not passed: {', '.join(missing)}",
                ),
            )

        outcome = gate_fn(store, state, cfg)
        state.gates.append(
            GateRecord(
                step=step.value,
                passed=outcome.passed,
                head=head_rec,
                at=utc_now(),
                reasons=list(outcome.reasons),
                details=dict(outcome.details),
            )
        )

        if outcome.passed:
            state.reset_failure(step)
            if step == Step.REPRO and "ac_freeze" in outcome.details:
                state.facts["ac_freeze"] = outcome.details["ac_freeze"]
                if outcome.details.get("has_injected"):
                    state.tier = merge_tier(state.tier, Tier.T3)
            elif step == Step.DIAGNOSE and outcome.details.get("architecture_choice_needed"):
                pc = outcome.details.get("premise_check") or {}
                state.facts["l0_elimination_triggered"] = True
                detail = (
                    "Evidence-backed architectural elimination option detected before coding.\n"
                    f"Existing alternative: {pc.get('existing_alternative', '')}\n"
                    f"Option A (local fix): {pc.get('option_a_local', '')}\n"
                    f"Option B (architectural elimination): {pc.get('option_b_architectural', '')}\n"
                    f'Choose via `fixctl accept {state.ticket} architecture --reason "option_a|option_b: ..."` '
                    f"then `fixctl resume {state.ticket}`."
                )
                state.stop(StopReason.ARCHITECTURE_CHOICE, detail)
                build_scorecard(store)
            elif step == Step.SCOPE:
                state.facts.pop("plan_rejected_digest", None)
                if int(outcome.details.get("sibling_sites", 0)) > 0:
                    state.tier = merge_tier(state.tier, Tier.T2)
            elif step == Step.FIX:
                state.facts.pop("rework_required_from_head", None)
                if outcome.details.get("head_sha"):
                    state.head_sha = str(outcome.details["head_sha"])
                if outcome.details.get("recommended_tier"):
                    state.tier = merge_tier(state.tier, Tier(str(outcome.details["recommended_tier"])))

                # Only record baseline_packages outside an active revision (never overwrite revision baseline!)
                if not state.active_revision and outcome.details.get("affected_packages"):
                    state.facts["baseline_packages"] = list(outcome.details["affected_packages"])

                if state.active_revision and state.worktree:
                    rev = state.active_revision
                    base_pkgs = set(
                        rev.get("baseline_packages") or state.facts.get("baseline_packages") or []
                    )
                    assessment = assess_revision_delta(
                        Path(state.worktree),
                        str(rev.get("baseline_head", state.base_sha)),
                        state.head_sha,
                        base_pkgs,
                        cfg,
                        requested_track=RevisionTrack(str(rev.get("requested_track", "proof"))),
                        human_no_proof=bool(rev.get("no_proof")),
                        escalated=bool(rev.get("escalated")),
                    )
                    rev["effective_track"] = assessment.effective_track.value
                    rev["assessment"] = assessment.to_dict()
                    if assessment.effective_track == RevisionTrack.FULL:
                        # Hard floor triggered: reopen SCOPE so it cannot be silently skipped
                        state.gates = [g for g in state.gates if g.step != Step.SCOPE.value]
            elif step == Step.PUBLISH:
                state.stop(StopReason.DONE, "All gates passed and publish is complete.")
                if state.active_revision:
                    closed = dict(state.active_revision)
                    closed["completed_at"] = utc_now()
                    closed["head_sha"] = state.head_sha
                    state.revisions.append(closed)
                    state.active_revision = None
                build_scorecard(store)
                run_post_publish_harvest = cfg.governance.auto_harvest_on_publish
        else:
            if outcome.next_action == "correct_plan":
                state.facts["plan_rejected_digest"] = _file_sha(store.path("scope.json"))
            elif outcome.next_action == "rework_fix":
                # Explicitly reopen Step.FIX for a new head commit and track fix attempt budget
                state.facts["rework_required_from_head"] = state.head_sha
                state.gates = [
                    g for g in state.gates if not (g.step == Step.FIX.value and g.head == state.head_sha)
                ]
                fix_reworks = int(state.facts.get("fix_reworks", 0)) + 1
                state.facts["fix_reworks"] = fix_reworks
                if fix_reworks > cfg.governance.max_fix_attempts:
                    state.stop(
                        StopReason.SECOND_FIX_FAILED,
                        f"Exceeded max_fix_attempts ({cfg.governance.max_fix_attempts}) during review rework.",
                    )
                    build_scorecard(store)
            elif step == Step.VERIFY and outcome.details.get("guard_broken") and state.active_revision:
                # Broken guard AC during revision trips Hard Floor -> escalate to FULL
                state.active_revision["escalated"] = True
                state.active_revision["effective_track"] = RevisionTrack.FULL.value
                state.gates = [
                    g
                    for g in state.gates
                    if g.step not in (Step.SCOPE.value, Step.FIX.value, Step.REVIEW.value, Step.VERIFY.value)
                ]
            elif outcome.next_action not in ("review_plan", "wait_review", "start_review"):
                fails = state.increment_failure(step)
                if fails >= cfg.governance.max_gate_failures:
                    state.stop(
                        StopReason.GATE_STUCK,
                        f"Step `{step.value}` failed {fails} times (limit {cfg.governance.max_gate_failures}): "
                        + "; ".join(outcome.reasons),
                    )
                    build_scorecard(store)

        result_outcome = outcome

    # Run auto-harvest OUTSIDE the transaction so `collect_harvest` reads the committed `state.json`!
    if run_post_publish_harvest:
        try:
            collect_harvest(store)
            promote_checklists(store, cfg.checklists_root)
        except Exception:
            pass
    return result_outcome


def start_revision(
    store: TicketStore,
    cfg: FixctlConfig,
    *,
    source: RevisionSource,
    summary: str,
    ref: str = "",
    requested_track: RevisionTrack = RevisionTrack.PROOF,
    retest: list[str] | None = None,
    no_proof: bool = False,
    no_ai_review: bool = False,
) -> dict[str, Any]:
    """Open an incremental follow-up revision on top of the current published head."""
    with store.transaction() as state:
        if not state.head_sha:
            raise ValueError("Cannot open a revision before a fix head exists")
        rev_id = f"rev-{len(state.revisions) + 1}"
        entry: dict[str, Any] = {
            "id": rev_id,
            "source": source.value,
            "ref": ref,
            "summary": summary,
            "baseline_head": state.head_sha,
            "baseline_packages": list(state.facts.get("baseline_packages", [])),
            "requested_track": requested_track.value,
            "effective_track": requested_track.value,
            "retest": list(retest or []),
            "no_proof": no_proof,
            "no_ai_review": no_ai_review,
            "escalated": requested_track == RevisionTrack.FULL,
            "opened_at": utc_now(),
        }
        state.active_revision = entry
        state.clear_stop()
        # HEAD_BOUND gates remain as immutable audit history for baseline_head (new commits have a new head_sha).
        # Only non-head-bound Step.SCOPE needs explicit invalidation on a FULL revision.
        if requested_track == RevisionTrack.FULL:
            state.gates = [g for g in state.gates if g.step != Step.SCOPE.value]
        return entry


def escalate_revision(store: TicketStore, reason: str) -> dict[str, Any]:
    with store.transaction() as state:
        if not state.active_revision:
            raise ValueError("No active revision to escalate")
        state.active_revision["escalated"] = True
        state.active_revision["effective_track"] = RevisionTrack.FULL.value
        state.active_revision["escalate_reason"] = reason
        state.clear_stop()
        reopen = {Step.SCOPE.value, Step.FIX.value, Step.REVIEW.value, Step.VERIFY.value, Step.PUBLISH.value}
        state.gates = [g for g in state.gates if g.step not in reopen]
        return dict(state.active_revision)


def resume_ticket(
    store: TicketStore,
    *,
    reply_ref: str = "",
    redo_steps: list[Step] | None = None,
) -> dict[str, Any]:
    with store.transaction() as state:
        prev = state.stopped
        state.clear_stop()
        if reply_ref:
            resumes = state.facts.setdefault("resumes", [])
            resumes.append({"reply": reply_ref, "previous_stop": prev, "at": utc_now()})
        reopened: list[str] = []
        if redo_steps:
            targets = {s.value for s in redo_steps}
            order = [s.value for s in CODE_STEPS]
            earliest = min((order.index(t) for t in targets if t in order), default=len(order))
            cascade = set(order[earliest:])
            state.gates = [g for g in state.gates if g.step not in cascade]
            for s in cascade:
                state.reset_failure(s)
            if Step.REPRO.value in cascade:
                state.facts.pop("ac_freeze", None)
            reopened = sorted(cascade)
        return {"ticket": state.ticket, "resumed": True, "reopened_steps": reopened}
