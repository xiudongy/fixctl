"""Deterministic state machine (`next`, `done`, `resume`, `revise`) for fixctl."""

from __future__ import annotations

import difflib
import hashlib
import os
import shutil
import subprocess
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fixctl.adapters.tracker import resolve_gh_env
from fixctl.core.config import FixctlConfig, strip_dot_slash
from fixctl.core.context_pack import (
    build_context_pack,
    build_rework_pack,
    build_shard_context_pack,
    current_failures,
    facts_entry,
)
from fixctl.core.evidence import approval, evidence_digest, invalidate_stale, overlay_inputs, requires_proof
from fixctl.core.gates import (
    GATES,
    merge_tier,
    pending_architecture,
    plan_review_required,
    required_review_kinds,
)
from fixctl.core.git_ops import (
    changed_files,
    current_head,
    file_exists_at_sha,
    is_dirty,
    lines_touched_near,
    rebase_worktree,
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
from fixctl.core.scorecard import reporting_transaction
from fixctl.core.state import GateRecord, ReviewIssue, TicketState, TicketStore, utc_now

T0_STEPS: tuple[Step, ...] = (Step.INTAKE, Step.REPRO, Step.REVIEW, Step.PUBLISH)
RESULT_FILES: dict[Step, str] = {
    Step.INTAKE: "preflight.json",
    Step.REPRO: "ac.json",
    Step.DIAGNOSE: "diagnosis.json",
    Step.SCOPE: "scope.json",
    Step.FIX: "risk.json",
    Step.REVIEW: "dispositions.json",
    Step.VERIFY: "verify.json",
    Step.EVIDENCE: "review-evidence.json",
    Step.PUBLISH: "published.json",
}

def steps_for_state(state: TicketState, cfg: FixctlConfig | None = None) -> tuple[Step, ...]:
    if state.tier == Tier.T0:
        if state.conclusion in (Verdict.DUPLICATE, Verdict.WONTFIX):
            return (Step.INTAKE, Step.PUBLISH)
        return T0_STEPS
    prefix: tuple[Step, ...] = (Step.INTAKE, Step.REPRO, Step.DIAGNOSE, Step.SCOPE)
    if state.active_revision:
        track = RevisionTrack(str(state.active_revision.get("effective_track", "proof")))
        if track == RevisionTrack.LITE or (
            track == RevisionTrack.UNIT and state.active_revision.get("no_ai_review")
        ):
            return (Step.FIX, Step.PUBLISH)
        if track == RevisionTrack.UNIT:
            return (Step.FIX, Step.REVIEW, Step.PUBLISH)
        prefix = (Step.SCOPE,) if track == RevisionTrack.FULL else ()
    checks = (
        (Step.VERIFY, Step.REVIEW) if cfg is None or cfg.verifier.verify_first else (Step.REVIEW, Step.VERIFY)
    )
    return (*prefix, Step.FIX, *checks, Step.EVIDENCE, Step.PUBLISH)


def missing_prerequisites(
    state: TicketState, target: Step, cfg: FixctlConfig | None = None
) -> list[str]:
    """Return any steps preceding `target` in `steps_for_state(state, cfg)` that have not passed."""
    steps = steps_for_state(state, cfg)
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
        state.facts.pop("superseded_plan_round", None)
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
    if existing and existing[-1].round > state.facts.get("superseded_plan_round", 0):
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
    existing = [
        r
        for r in state.reviews
        if r.head == head
        and r.kind in {k.value for k in kinds}
        and r.round > state.facts.get("superseded_round", 0)
    ]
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


def _is_high_risk_ticket(store: TicketStore, state: TicketState) -> bool:
    """Return True if the ticket is T3, has risk triggers in `risk.json`, or had high/critical findings."""
    if state.tier == Tier.T3:
        return True
    risk = store.read_json("risk.json")
    if isinstance(risk, dict) and risk.get("triggers"):
        return True
    for rev in state.reviews:
        if rev.kind == ReviewKind.PLAN.value:
            continue
        rdata = store.read_json(rev.file)
        for f in rdata.get("findings") or []:
            if isinstance(f, dict) and str(f.get("severity", "")).lower() in ("critical", "high"):
                return True
    return False


def _valid_scope_shards(scope: dict[str, Any]) -> list[dict[str, Any]]:
    """Return disjoint parallel fix shards declared in `scope.json` (empty unless >= 2 valid shards)."""
    raw = scope.get("shards")
    if not isinstance(raw, list) or len(raw) < 2:
        return []
    seen_ids: set[str] = set()
    seen_files: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            return []
        sid = str(item.get("id", "")).strip()
        sfiles = [strip_dot_slash(str(f).strip()) for f in (item.get("files") or []) if str(f).strip()]
        if not sid or sid in seen_ids or not sfiles:
            return []
        if any(f in seen_files for f in sfiles):
            return []
        seen_ids.add(sid)
        seen_files.update(sfiles)
        out.append(item)
    return out


def compute_next(store: TicketStore, cfg: FixctlConfig) -> NextInstruction:
    """Determine the exact next step, actor, brief, or STOP instruction."""
    if not store.exists():
        return NextInstruction(
            kind="ERROR",
            detail=f"Ticket {store.ticket} does not exist. Run `fixctl intake {store.ticket}` first.",
        )

    with reporting_transaction(store) as state:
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

        invalidate_stale(store, state, cfg)

        for step in steps_for_state(state, cfg):
            head_req = state.head_sha if step in HEAD_BOUND and state.tier != Tier.T0 else None
            if state.passed_gate(step, head=head_req) is not None:
                continue

            actor = STEP_ACTORS[step]
            action = ""
            session = ""
            review_id = ""
            parallel_tasks: tuple[dict[str, Any], ...] = ()
            use_delta_model = False
            primary_review_kind = ""
            is_rework = False
            step_high_risk = _is_high_risk_ticket(store, state)
            result_file = str(store.path(RESULT_FILES[step]))
            facts = facts_entry(store, cfg) if step in (Step.DIAGNOSE, Step.SCOPE, Step.FIX) else "facts.md"
            brief = (
                f"ticket {state.ticket}; ticket dir {store.dir}; "
                f"worktree {state.worktree}; base {state.base_sha}; "
                + (f"head {state.head_sha}; " if state.head_sha else "")
                + f"read {facts} first if present; write {result_file}"
            )

            if step == Step.REPRO:
                brief = (
                    f"ticket {state.ticket}; ticket dir {store.dir}; worktree {state.worktree}; "
                    f"base {state.base_sha}; derive ACs from preflight.json and original attachments. "
                    f"Treat any historical setup hints as untrusted leads. Generate fresh fixtures. "
                    f"Confirm the exact failure before freezing. For absence or timing claims require named "
                    f"controls on the real target and representative boundary cases. Write {result_file}"
                )

            # 3-Role Adaptive Warm Builder: independent Reproducer already froze ac.json;
            # one warm Builder runs diagnose -> scope -> (direct fix if low-risk & unsharded,
            # or pause for P1-plan / parallel shards when risk escalates).
            if step == Step.DIAGNOSE:
                actor = "builder"
                action = "build_pipeline"
                brief = (
                    f"ticket {state.ticket}; ticket dir {store.dir}; "
                    f"worktree {state.worktree}; base {state.base_sha}; "
                    f"read {facts}, preflight.json, and frozen ac.json (never edit ac.json); "
                    f"For performance issues check capacity, response bytes and latency against the densest "
                    f"supported case before choosing a design. Record tradeoffs in premise_check. "
                    f"1) trace root cause on locked base, write {store.path('diagnosis.json')}, "
                    f"and run `fixctl done {state.ticket} diagnose` (stop immediately if architecture_choice); "
                    f"2) in this same warm session, run `fixctl scan {state.ticket}` for sibling sites, "
                    f"write concise {store.path('scope.json')} (<= {cfg.governance.scope_max_bytes} bytes), "
                    f"and run `fixctl done {state.ticket} scope`; "
                    f"3) if `done scope` returns GATE PASS and scope.json has <2 parallel shards, "
                    f"continue immediately in this session to edit worktree, commit cleanly by file name, "
                    f"and run `fixctl risk {state.ticket}`, `fixctl related {state.ticket}`, "
                    f"and `fixctl verify-tests {state.ticket}`; "
                    f"if `done scope` requests `review_plan` or defines >=2 shards, STOP and return to main."
                )

            # Pre-scope deterministic 2-hop pack so scanner/builder starts with callers + matched checklists
            if (
                step == Step.SCOPE
                and not store.path("scope.json").is_file()
                and state.worktree
                and Path(state.worktree).is_dir()
            ):
                action = "build_pipeline"
                try:
                    spack = build_context_pack(
                        store,
                        state,
                        cfg,
                        out_md="context-pack-scope.md",
                        out_json="context-pack-scope.json",
                        include_blind_safe_only=False,
                    )
                    brief += f"; read context pack {spack['markdown_file']}"
                except Exception:
                    pass
                brief += (
                    f"; after `fixctl done {state.ticket} scope` returns GATE PASS (and <2 shards), "
                    f"continue directly to fix, commit, and run risk/related/verify-tests"
                )

            # Enrich fixer brief: stateless short-context rework pack OR parallel shards OR full context pack
            if step == Step.FIX and state.worktree and Path(state.worktree).is_dir():
                if state.facts.get("rework_required_from_head"):
                    is_rework = True
                    action = "rework_fix"
                    session = "fresh"
                    verify_fails = state.facts.get("verify_failed_reasons") or []
                    if verify_fails:
                        vf_summary = "; ".join(
                            str(x) for x in verify_fails[:4] + current_failures(store, state)
                        )
                        vf_summary += f". Check all failures via fixctl summary {state.ticket} --failed"
                        brief = (
                            f"ticket {state.ticket}; ticket dir {store.dir}; "
                            f"worktree {state.worktree}; base {state.base_sha}; "
                            + (f"head {state.head_sha}; " if state.head_sha else "")
                            + f"FRESH short-context rework session for "
                            f"{'pre-review verify failure' if cfg.verifier.verify_first else 'proof failure'}: {vf_summary}; "
                            f"read {store.path('verify.json')} and {store.path('ac.json')}; "
                            f"fix failing ACs, commit cleanly, and run risk/related/verify-tests"
                        )
                    else:
                        last_round = max(
                            (r.round for r in state.reviews if r.kind != ReviewKind.PLAN.value),
                            default=1,
                        )
                        try:
                            rw_pack = build_rework_pack(store, state, cfg, round_num=last_round)
                            brief = (
                                f"ticket {state.ticket}; ticket dir {store.dir}; "
                                f"worktree {state.worktree}; base {state.base_sha}; "
                                + (f"head {state.head_sha}; " if state.head_sha else "")
                                + f"FRESH short-context rework session (do not resume bloated prior fixer context); "
                                f"read rework pack {rw_pack['markdown_file']}; "
                                f"fix ONLY open findings, commit cleanly, and update {result_file}"
                            )
                        except Exception:
                            brief += "; FRESH short-context rework session for open review findings"
                else:
                    shards = (
                        _valid_scope_shards(store.read_json("scope.json"))
                        if cfg.governance.parallel_fix_shards
                        else []
                    )
                    if len(shards) >= 2:
                        action = "parallel_fix"
                        session = "fresh"
                        shard_tasks: list[dict[str, Any]] = []
                        for shard in shards:
                            sid = str(shard.get("id", "shard")).strip()
                            stier = str(shard.get("tier", "")).strip()
                            try:
                                sh_pack = build_shard_context_pack(store, state, cfg, shard, shards)
                                sh_note = f"; read shard pack {sh_pack['markdown_file']}"
                            except Exception:
                                sh_note = ""
                            owned_str = ", ".join(
                                strip_dot_slash(str(f)) for f in (shard.get("files") or []) if str(f).strip()
                            )
                            sh_brief = (
                                f"ticket {state.ticket}; shard {sid}; ticket dir {store.dir}; "
                                f"worktree {state.worktree}; base {state.base_sha}; "
                                f"edit ONLY owned files [{owned_str}]{sh_note}; "
                                f"do not touch sibling shard files"
                            )
                            shard_tasks.append(
                                {
                                    "id": f"fix-{sid}",
                                    "shard_id": sid,
                                    "files": [
                                        strip_dot_slash(str(f))
                                        for f in (shard.get("files") or [])
                                        if str(f).strip()
                                    ],
                                    "actor": "fixer",
                                    "session": "fresh",
                                    "result_file": result_file,
                                    "brief": sh_brief,
                                    "agent_line": cfg.models.for_role(
                                        "fixer",
                                        tier=state.tier,
                                        high_risk=step_high_risk,
                                        failed_attempts=state.failed_attempts(step),
                                        shard_tier=stier,
                                    ),
                                }
                            )
                        parallel_tasks = tuple(shard_tasks)
                        brief = (
                            f"ticket {state.ticket}; launch {len(shard_tasks)} parallel disjoint fixer shards "
                            f"(see PARALLEL TASKS), then stage/commit and write {result_file}"
                        )
                    else:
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
                    if r.kind == ReviewKind.PLAN.value
                    and r.round > state.facts.get("superseded_plan_round", 0)
                    and store.path(r.file).is_file()
                ]
                # Enforce `max_plan_rechecks` BEFORE asking for another scope rewrite so rejected P2 stops immediately!
                if len(completed_plan_revs) >= cfg.governance.max_plan_rechecks and (
                    store.read_json(completed_plan_revs[-1].file).get("verdict") != "approve"
                ):
                    state.stop(
                        StopReason.PLAN_REVIEW_LIMIT,
                        f"Plan review limit ({cfg.governance.max_plan_rechecks}) reached; human guidance needed.",
                    )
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
                    if completed_plan_revs and issue.round > completed_plan_revs[-1].round:
                        prev_rev = completed_plan_revs[-1]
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
                superseded = state.facts.get("superseded_round", 0)
                code_rounds = {r.round for r in state.reviews if r.kind != ReviewKind.PLAN.value and r.round > superseded}
                if len(code_rounds) > cfg.governance.max_review_rounds:
                    state.stop(
                        StopReason.GATE_STUCK,
                        f"Review round limit ({cfg.governance.max_review_rounds}) exceeded.",
                    )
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
                        and superseded < r.round < cur_round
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
                    review_high_risk = step_high_risk or delta_mode == "expanded_delta"

                    def _review_brief(item: ReviewIssue, note: str = pack_note) -> str:
                        if (
                            requires_proof(state)
                            and cfg.verifier.verify_first
                            and item.kind in ("combined", "tests")
                        ):
                            note += (
                                f"; audit both sides and raw logs in verify.json. Include evidence_digest={evidence_digest(store)} "
                                "in your review JSON only if you independently confirmed the proof"
                            )
                        return (
                            f"ticket {state.ticket}; ticket dir {store.dir}; review {item.id} ({item.kind}); "
                            f"worktree {state.worktree}; base {state.base_sha}; head {state.head_sha}"
                            f"{note}; do not read fixer reasoning or facts.md; write {store.path(item.file)}"
                        )

                    target = pending[0]
                    actor = "reviewer"
                    action = "review_code"
                    session = "fresh"
                    review_id = target.id
                    result_file = str(store.path(target.file))
                    brief = _review_brief(target)
                    primary_review_kind = target.kind
                    step_high_risk = review_high_risk
                    if cfg.governance.parallel_reviews and len(pending) > 1:
                        parallel_tasks = tuple(
                            {
                                "review_id": item.id,
                                "kind": item.kind,
                                "actor": "reviewer",
                                "session": "fresh",
                                "result_file": str(store.path(item.file)),
                                "brief": _review_brief(item),
                                "agent_line": cfg.models.for_role(
                                    "reviewer",
                                    tier=state.tier,
                                    delta=use_delta_model,
                                    review_kind=item.kind,
                                    high_risk=review_high_risk,
                                    failed_attempts=state.failed_attempts(step),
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

            elif step == Step.EVIDENCE:
                action = "review_evidence"
                session = "fresh"
                primary_review_kind = "tests"
                digest = evidence_digest(store)
                issued = state.facts.get("issued_evidence", {})
                if issued.get("digest") != digest or issued.get("head") != state.head_sha:
                    review_id = f"E-{uuid.uuid4().hex}"
                    issued = {
                        "file": f"review-{review_id}.json",
                        "head": state.head_sha,
                        "digest": digest,
                        "id": review_id,
                    }
                    state.facts["issued_evidence"] = issued
                review_id = issued["id"]
                result_file = str(store.path(issued["file"]))
                brief = (
                    f"ticket {state.ticket}; ticket dir {store.dir}; head {state.head_sha}; "
                    f"independently audit preflight.json, ac.json, scripts and both logs cited by verify.json. "
                    f"Check the actual RED reason and each guard. Set evidence_digest={digest} "
                    f"and review_id={review_id}; write {result_file}"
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
                    tier=state.tier,
                    delta=use_delta_model,
                    review_kind=primary_review_kind,
                    high_risk=step_high_risk,
                    failed_attempts=state.failed_attempts(step),
                    rework=is_rework,
                ),
                review_id=review_id,
                action=action,
                session=session,
                parallel_tasks=parallel_tasks,
            )

        state.stop(StopReason.DONE, "All verification gates passed and publish is complete.")
        if state.active_revision:
            closed = dict(state.active_revision)
            closed["completed_at"] = utc_now()
            closed["head_sha"] = state.head_sha
            state.revisions.append(closed)
            state.active_revision = None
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


def apply_verification_acceptance(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> None:
    """Reopen verification only when a human resolved the original same-head failure."""
    failed = state.last_gate(Step.VERIFY)
    if (
        not failed
        or failed.passed
        or failed.head != state.head_sha
        or state.facts.get("rework_required_from_head") != state.head_sha
        or failed.details.get("evidence_digest") != evidence_digest(store)
    ):
        return
    checked = GATES[Step.VERIFY](store, state, cfg)
    if checked.passed and checked.details.get("accepted_failure"):
        state.facts.pop("rework_required_from_head", None)
        state.facts.pop("verify_failed_reasons", None)


def run_lint_gate(store: TicketStore, step: Step, cfg: FixctlConfig) -> GateOutcome:
    """Read-only dry-run gate precheck (zero `state.json` mutation, zero failure counter increment)."""
    state = store.read()
    _sync_worktree_head(state)
    missing = missing_prerequisites(state, step, cfg)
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
    with reporting_transaction(store) as state:
        _sync_worktree_head(state)

        head_rec = state.head_sha if step in HEAD_BOUND and state.tier != Tier.T0 else None
        if step == Step.EVIDENCE:
            invalidate_stale(store, state, cfg)
        if (
            idempotent
            and step in (Step.INTAKE, Step.VERIFY, Step.EVIDENCE, Step.PUBLISH)
            and state.passed_gate(step, head=head_rec) is not None
        ):
            return GateOutcome(passed=True, details={"already_passed": True})

        # Enforce strict pipeline ordering: cannot skip prerequisite steps
        missing = missing_prerequisites(state, step, cfg)
        if missing:
            return GateOutcome(
                passed=False,
                reasons=(
                    f"cannot pass `{step.value}` out of order; prerequisite step(s) not passed: {', '.join(missing)}",
                ),
            )

        outcome = gate_fn(store, state, cfg)
        if step == Step.EVIDENCE and not outcome.passed:
            state.facts.pop("issued_evidence", None)
        if outcome.passed and step == Step.REVIEW and requires_proof(state):
            outcome.details["review_hashes"] = {
                r.file: _file_sha(store.path(r.file))
                for r in state.reviews
                if r.head == head_rec and r.round == outcome.details.get("round") and r.kind != "plan"
            }
        if step == Step.REPRO and facts_entry(store, cfg) == "facts-index.md":
            outcome.details["facts_entry"] = "facts-index.md"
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

        state.facts.setdefault("delivery_events", []).append(
            {
                "step": step.value,
                "at": state.gates[-1].at,
                "head": state.head_sha,
                "base": state.base_sha,
                "revision": (state.active_revision or {}).get("id"),
                "passed": outcome.passed,
                "action": outcome.next_action,
            }
        )
        if outcome.passed:
            state.reset_failure(step)
            if step in (Step.VERIFY, Step.EVIDENCE):
                state.facts.pop("issued_evidence", None)
            if step == Step.REVIEW and requires_proof(state) and cfg.verifier.verify_first:
                # A combined or tests reviewer can cover the already-available evidence in the same session.
                digest = evidence_digest(store)
                verified = state.passed_gate(Step.VERIFY, head=head_rec)
                for issue in state.reviews:
                    if (
                        issue.head != head_rec
                        or issue.kind not in ("combined", "tests")
                        or issue.round != outcome.details.get("round")
                    ):
                        continue
                    audit = store.read_json(issue.file)
                    if (
                        verified
                        and digest
                        and verified.details.get("evidence_digest") == digest
                        and audit.get("evidence_digest") == digest
                        and audit.get("verdict") == "approve"
                    ):
                        state.gates.append(
                            GateRecord(
                                "evidence",
                                True,
                                head_rec,
                                utc_now(),
                                details=approval(store, issue.file, digest),
                            )
                        )
                        break
            if step == Step.DIAGNOSE:
                state.facts["capacity_exceeded"] = bool(outcome.details.get("capacity_exceeded"))
            if step == Step.REPRO and "ac_freeze" in outcome.details:
                if not state.facts.get("ac_freeze"):
                    _snapshot_oracle(store, state, cfg)
                state.facts["ac_freeze"] = outcome.details["ac_freeze"]
                if outcome.details.get("has_injected"):
                    state.tier = merge_tier(state.tier, Tier.T3)
            elif step == Step.DIAGNOSE and outcome.details.get("architecture_choice_needed"):
                pc = outcome.details.get("premise_check") or {}
                if outcome.details.get("capacity_exceeded"):
                    cap = pc["capacity"]
                    premise = f"Required {cap['required']} exceeds limit {cap['limit']}. {cap['measurement']}"
                else:
                    state.facts["l0_elimination_triggered"] = True
                    premise = f"Evidence-backed architectural elimination option. Existing alternative: {pc.get('existing_alternative', '')}"
                detail = (
                    f"{premise}\n"
                    f"Option A (local fix): {pc.get('option_a_local', '')}\n"
                    f"Option B (architectural): {pc.get('option_b_architectural', '')}\n"
                    f'Choose via `fixctl accept {state.ticket} architecture --reason "option_a|option_b: ..."` '
                    f"then `fixctl resume {state.ticket}`."
                )
                state.stop(StopReason.ARCHITECTURE_CHOICE, detail)
            elif step == Step.SCOPE:
                state.facts.pop("plan_rejected_digest", None)
                if int(outcome.details.get("sibling_sites", 0)) > 0:
                    state.tier = merge_tier(state.tier, Tier.T2)
            elif step == Step.FIX:
                state.facts.pop("rework_required_from_head", None)
                state.facts.pop("verify_failed_reasons", None)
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
                reworks = int(state.facts.get("fix_reworks", 0))
                rounds = {r.round for r in state.reviews if r.kind != ReviewKind.PLAN.value}
                prior = next((g for g in state.gates[:-1] if g.step == "publish" and g.passed), None)
                if prior:
                    state.facts.setdefault(
                        "first_delivery", {"at": prior.at, "reworks": None, "first_round_pass": None}
                    )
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
                state.stop(StopReason.DONE, "All gates passed and publish is complete.")
                if state.active_revision:
                    closed = dict(state.active_revision)
                    closed["completed_at"] = utc_now()
                    closed["head_sha"] = state.head_sha
                    state.revisions.append(closed)
                    state.active_revision = None
                run_post_publish_harvest = cfg.governance.auto_harvest_on_publish
        else:
            if outcome.next_action == "correct_plan":
                state.facts["plan_rejected_digest"] = _file_sha(store.path("scope.json"))
            elif outcome.next_action == "rework_fix":
                # Explicitly reopen Step.FIX for a new head commit and track fix attempt budget.
                # Also mark review_escalated so adaptive T1 splits into attack + tests on subsequent rounds.
                state.facts["rework_required_from_head"] = state.head_sha
                state.facts["review_escalated"] = True
                if step == Step.EVIDENCE:
                    state.facts["verify_failed_reasons"] = list(outcome.reasons)
                state.gates = [
                    g for g in state.gates if not (g.step == Step.FIX.value and g.head == state.head_sha)
                ]
                state.facts["delivery_events"][-1]["action"] = "rework_fix"
                fix_reworks = int(state.facts.get("fix_reworks", 0)) + 1
                state.facts["fix_reworks"] = fix_reworks
                if fix_reworks > cfg.governance.max_fix_attempts:
                    state.stop(
                        StopReason.SECOND_FIX_FAILED,
                        f"Exceeded max_fix_attempts ({cfg.governance.max_fix_attempts}) during review rework.",
                    )
            elif step == Step.VERIFY and outcome.details.get("guard_broken") and state.active_revision:
                # Broken guard AC during revision trips Hard Floor -> escalate to FULL
                state.active_revision["escalated"] = True
                state.active_revision["effective_track"] = RevisionTrack.FULL.value
                state.gates = [
                    g
                    for g in state.gates
                    if g.step not in (Step.SCOPE.value, Step.FIX.value, Step.REVIEW.value, Step.VERIFY.value)
                ]
            elif (
                step == Step.VERIFY
                and requires_proof(state)
                and outcome.next_action != "refresh_proof"
                and (store.read_json("verify.json").get("head_sha") == state.head_sha)
            ):
                # Pre-review deterministic verification failed on current head -> reopen FIX cleanly
                # so a fresh rework fixer repairs the failing ACs before spending LLM review tokens.
                state.facts["rework_required_from_head"] = state.head_sha
                state.facts["verify_failed_reasons"] = list(outcome.reasons)
                # Preserve the successful fix receipt. Rework masks it until a new head or
                # an explicit human decision resolves the exact failed verification.
                state.facts["delivery_events"][-1]["action"] = "rework_fix"
                fix_reworks = int(state.facts.get("fix_reworks", 0)) + 1
                state.facts["fix_reworks"] = fix_reworks
                if fix_reworks > cfg.governance.max_fix_attempts:
                    state.stop(
                        StopReason.SECOND_FIX_FAILED,
                        f"Exceeded max_fix_attempts ({cfg.governance.max_fix_attempts}) during pre-review verify rework.",
                    )
            elif outcome.next_action not in ("review_plan", "wait_review", "start_review"):
                fails = state.increment_failure(step)
                if fails >= cfg.governance.max_gate_failures:
                    state.stop(
                        StopReason.GATE_STUCK,
                        f"Step `{step.value}` failed {fails} times (limit {cfg.governance.max_gate_failures}): "
                        + "; ".join(outcome.reasons),
                    )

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
        if state.active_revision:
            raise ValueError("Finish the active revision before opening another one")
        if state.tier == Tier.T0 or not state.passed_gate(Step.PUBLISH, head=state.head_sha):
            raise ValueError("Finish initial evidence review and publish before opening a revision")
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


def _snapshot_oracle(store: TicketStore, state: TicketState, cfg: FixctlConfig | None = None) -> None:
    """Retain the actual inputs at freeze time, even if edited before a later resume."""
    version = state.facts.get("oracle_version", 1)
    history = store.path("oracle-history")
    history.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=history) as temp:
        snapshot = Path(temp) / "snapshot"
        snapshot.mkdir()
        for name in ("ac.json", "verify.json", "repro", "proof"):
            source = store.path(name)
            if source.is_symlink():
                raise ValueError(f"Cannot archive a symlink at {name}")
            if source.is_dir():
                shutil.copytree(source, snapshot / name, symlinks=True)
            elif source.is_file():
                shutil.copyfile(source, snapshot / name)
        if cfg:
            for relative, content in overlay_inputs(cfg, state).items():
                target = snapshot / "overlay" / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
        # A prior interrupted transaction may already have left an archive.
        while (history / str(version)).exists():
            version += 1
        snapshot.rename(history / str(version))
    state.facts["oracle_version"] = version


def _archive_oracle(store: TicketStore, state: TicketState) -> None:
    if not state.facts.get("oracle_version"):  # Tickets frozen by earlier releases.
        _snapshot_oracle(store, state)
    version = state.facts["oracle_version"]
    snapshot = store.path(f"oracle-history/{version}")
    shutil.copyfile(store.state_path, snapshot / "state.json")
    if store.path("verify.json").is_file():
        shutil.copyfile(store.path("verify.json"), snapshot / "last-verify.json")
    # Previous decisions remain in the archived state, tied to the original ACs and reviews.
    state.decisions.clear()
    state.waivers.clear()
    state.acceptances.clear()
    state.facts["oracle_version"] = version + 1
    for kind, key in (("plan", "superseded_plan_round"), ("code", "superseded_round")):
        rounds = [r.round for r in state.reviews if (r.kind == "plan") == (kind == "plan")]
        state.facts[key] = max([state.facts.get(key, 0), *rounds])
    state.facts.pop("issued_evidence", None)
    state.facts.pop("plan_rejected_digest", None)
    store.path("verify.json").unlink(missing_ok=True)


def resume_ticket(
    store: TicketStore,
    *,
    reply_ref: str = "",
    redo_steps: list[Step] | None = None,
    cfg: FixctlConfig | None = None,
) -> dict[str, Any]:
    with store.transaction() as state:
        prev = state.stopped
        if pending_architecture(store, state) and not set(redo_steps or []) & {
            Step.INTAKE,
            Step.REPRO,
            Step.DIAGNOSE,
        }:
            raise ValueError("Accept the current architecture choice or reopen diagnosis before resuming")
        state.clear_stop()
        if reply_ref:
            resumes = state.facts.setdefault("resumes", [])
            resumes.append({"reply": reply_ref, "previous_stop": prev, "at": utc_now()})
        reopened: list[str] = []
        if redo_steps:
            targets = {s.value for s in redo_steps}
            order = [s.value for s in steps_for_state(state, cfg)]
            earliest = min((order.index(t) for t in targets if t in order), default=len(order))
            cascade = set(order[earliest:])
            state.gates = [g for g in state.gates if g.step not in cascade]
            for s in cascade:
                state.reset_failure(s)
            if Step.REPRO.value in cascade:
                if state.facts.get("ac_freeze"):
                    _archive_oracle(store, state)
                state.facts.pop("ac_freeze", None)
            reopened = sorted(cascade)
        return {"ticket": state.ticket, "resumed": True, "reopened_steps": reopened}


def rebase_ticket(
    store: TicketStore,
    cfg: FixctlConfig,
    *,
    onto_ref: str = "",
    fetch: bool = True,
) -> dict[str, Any]:
    """Safely rebase a ticket worktree onto the latest default branch and re-anchor `base_sha`.

    Preserves `original_base_sha` and `rebase_history` in `state.facts` for full auditability,
    so `risk`, `related`, and `review` inspect ONLY the ticket's own diff rather than upstream drift.
    Aborts cleanly on conflicts without mutating `state.json`.
    """
    state = store.read()
    wt = Path(state.worktree) if state.worktree else None
    if wt is None or not wt.is_dir():
        return {"ok": False, "error": f"worktree missing: {state.worktree!r}", "conflicts": []}

    fetched = False
    fetch_error = ""
    if fetch:
        gh_env = resolve_gh_env(cfg)
        if gh_env is not None:
            proc = subprocess.run(
                ["git", "-c", "core.quotePath=false", "-C", str(cfg.repo_root), "fetch", "origin", "--quiet"],
                env=gh_env,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=30.0,
            )
            fetched = proc.returncode == 0
            if not fetched:
                fetch_error = proc.stderr.strip()
        else:
            fres = run_git(cfg.repo_root, "fetch", "origin", "--quiet", timeout=30.0)
            fetched = fres.code == 0
            if not fetched:
                fetch_error = fres.stderr.strip()

    ref = onto_ref.strip() or f"origin/{cfg.default_branch}"
    target_sha = resolve_ref(cfg.repo_root, ref) or resolve_ref(cfg.repo_root, cfg.default_branch)
    if not target_sha:
        return {"ok": False, "error": f"cannot resolve rebase target ref {ref!r}", "conflicts": []}

    old_base = state.base_sha
    old_head = current_head(wt)
    if target_sha == old_base:
        return {
            "ok": True,
            "rebased": False,
            "base_sha": old_base,
            "head_sha": old_head,
            "target_ref": ref,
            "fetched": fetched,
            "fetch_error": fetch_error,
            "conflicts": [],
        }

    ok, head_or_err, conflicts = rebase_worktree(wt, target_sha)
    if not ok:
        return {
            "ok": False,
            "rebased": False,
            "error": head_or_err,
            "target_ref": ref,
            "target_sha": target_sha,
            "fetched": fetched,
            "fetch_error": fetch_error,
            "conflicts": conflicts,
        }

    new_head = head_or_err
    with store.transaction() as st:
        st.facts.setdefault("original_base_sha", old_base)
        history = st.facts.setdefault("rebase_history", [])
        if isinstance(history, list):
            history.append(
                {
                    "from_base": old_base,
                    "to_base": target_sha,
                    "from_head": old_head,
                    "to_head": new_head,
                    "target_ref": ref,
                    "at": utc_now(),
                }
            )
        st.base_sha = target_sha
        st.head_sha = new_head
        if st.stopped and str(st.stopped.get("reason", "")) == StopReason.STALE_BASE.value:
            st.clear_stop()

    return {
        "ok": True,
        "rebased": True,
        "from_base": old_base,
        "base_sha": target_sha,
        "from_head": old_head,
        "head_sha": new_head,
        "target_ref": ref,
        "fetched": fetched,
        "fetch_error": fetch_error,
        "conflicts": [],
    }


def _parse_iso_utc(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def issue_role_lease(
    store: TicketStore,
    role: str,
    *,
    session_id: str = "",
    target_file: str = "",
    ttl_seconds: int = 1800,
) -> dict[str, Any]:
    """Issue a time-bounded runtime-agnostic role lease (e.g., `reviewer` for Antigravity/Codex)."""
    clean_role = role.strip().lower()
    if clean_role not in ("reviewer", "fixer", "reproducer", "builder", "scanner", "harvester"):
        raise ValueError(f"Unsupported lease role: {role!r}")
    now = datetime.now(UTC).replace(microsecond=0)
    expires = (now + timedelta(seconds=max(60, int(ttl_seconds)))).isoformat().replace("+00:00", "Z")
    lease = {
        "id": f"lease-{uuid.uuid4().hex[:10]}",
        "role": clean_role,
        "session_id": session_id.strip(),
        "file": Path(target_file.strip()).name if target_file.strip() else "",
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": expires,
    }
    with store.transaction() as st:
        raw_leases = st.facts.get("role_leases")
        leases = [x for x in raw_leases if isinstance(x, dict)] if isinstance(raw_leases, list) else []
        active = [
            x
            for x in leases
            if (_parse_iso_utc(str(x.get("expires_at", ""))) or now) > now
        ]
        active.append(lease)
        st.facts["role_leases"] = active
    return lease


def revoke_role_lease(store: TicketStore, lease_id: str) -> bool:
    """Revoke an active role lease by ID (or `'all'` to clear all leases)."""
    with store.transaction() as st:
        raw_leases = st.facts.get("role_leases")
        leases = [x for x in raw_leases if isinstance(x, dict)] if isinstance(raw_leases, list) else []
        if lease_id == "all":
            had = bool(leases)
            st.facts["role_leases"] = []
            return had
        remaining = [x for x in leases if str(x.get("id", "")) != lease_id]
        st.facts["role_leases"] = remaining
        return len(remaining) < len(leases)


def list_role_leases(store: TicketStore) -> list[dict[str, Any]]:
    state = store.read()
    now = datetime.now(UTC)
    raw_leases = state.facts.get("role_leases")
    if not isinstance(raw_leases, list):
        return []
    return [
        x
        for x in raw_leases
        if isinstance(x, dict) and (_parse_iso_utc(str(x.get("expires_at", ""))) or now) > now
    ]
