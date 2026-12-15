"""Deterministic state machine (`next`, `done`, `resume`, `revise`) for fixctl."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fixctl.adapters.tracker import resolve_gh_env
from fixctl.core.config import FixctlConfig, strip_dot_slash
from fixctl.core.context_pack import facts_entry
from fixctl.core.decision import Decision, decide, observe, sync_head
from fixctl.core.decision import steps_for_state as steps_for_state
from fixctl.core.dispatch import Dispatch
from fixctl.core.evidence import approval, evidence_digest, overlay_inputs
from fixctl.core.gates import (
    GATES,
    pending_architecture,
)
from fixctl.core.git_ops import (
    changed_files,
    current_head,
    file_exists_at_sha,
    is_dirty,
    is_production_file,
    lines_touched_near,
    rebase_worktree,
    resolve_ref,
    run_git,
)
from fixctl.core.harvest import collect_harvest, promote_checklists
from fixctl.core.models import (
    HEAD_BOUND,
    GateOutcome,
    NextInstruction,
    ReviewKind,
    RevisionSource,
    Step,
    StopReason,
)
from fixctl.core.scorecard import record_delivery, reporting_transaction
from fixctl.core.state import GateRecord, TicketState, TicketStore, utc_now


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _check_base_drift(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> bool:
    """Before the first fix commit, check if default branch moved over cited diagnosis/scope lines.
    Syncs the worktree cleanly to `latest_ref` and surgically reopens only affected steps."""
    if state.conclusion is not None or (state.head_sha and state.head_sha != state.base_sha):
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


def compute_next(store: TicketStore, cfg: FixctlConfig) -> NextInstruction:
    """Determine the exact next step, actor, brief, or STOP instruction."""
    if not store.exists():
        return NextInstruction(
            kind="ERROR",
            detail=f"Ticket {store.ticket} does not exist. Run `fixctl intake {store.ticket}` first.",
        )

    with reporting_transaction(store) as state:
        if not state.stopped:
            _check_base_drift(store, state, cfg)
        if not state.stopped:
            sync_head(state)
            decision = decide(observe(store, state, cfg))
            _invalidate(state, decision)
            if decision.next_step:
                run_id = os.environ.get("FIXCTL_RUN") or os.environ.get("CLAUDE_SESSION_ID")
                if run_id and state.run is None:
                    state.run = {"id": run_id, "claimed_at": utc_now()}
                return Dispatch(store, state, cfg).issue(decision.next_step)
            _complete(state)
        stopped = state.stopped or {}
        reason = StopReason(stopped.get("reason", "blocked"))
        return NextInstruction(kind="STOP", stop_reason=reason, detail=stopped.get("detail", ""))


def _complete(state: TicketState) -> None:
    state.stop(StopReason.DONE, "All gates passed and publish is complete.")
    if state.active_revision:
        state.revisions.append(dict(state.active_revision, completed_at=utc_now(), head_sha=state.head_sha))
        state.active_revision = None


def _invalidate(state: TicketState, decision: Decision) -> None:
    if not decision.invalid:
        return
    if Step.DIAGNOSE in decision.invalid:
        state.facts["diagnosis_wrong_handled"] = utc_now()
        _reopen(state, Step.DIAGNOSE)
        return
    state.facts.pop("issued_evidence", None)
    if Step.REVIEW in decision.invalid:
        state.facts["superseded_round"] = max((r.round for r in state.reviews if r.kind != "plan"), default=0)
    state.gates = [g for g in state.gates if g.head != state.head_sha or g.step not in decision.invalid]


def _reopen(state: TicketState, first: Step, cfg: FixctlConfig | None = None) -> set[str]:
    steps = steps_for_state(state, cfg)
    cascade = {s.value for s in steps[steps.index(first) :]}
    if Step.SCOPE in cascade:
        state.facts["superseded_plan_round"] = max(
            (r.round for r in state.reviews if r.kind == "plan"), default=0
        )
    if Step.REVIEW in cascade:
        state.facts["superseded_round"] = max((r.round for r in state.reviews if r.kind != "plan"), default=0)
    if Step.EVIDENCE in cascade:
        state.facts.pop("issued_evidence", None)
    state.gates = [g for g in state.gates if g.step not in cascade]
    for s in cascade:
        state.reset_failure(s)
    return cascade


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
    sync_head(state)
    plan = decide(observe(store, state, cfg))
    if error := plan.prerequisite_error(step):
        return GateOutcome(False, (error,))
    return GATES[step](store, state, cfg)


def investigate(store: TicketStore, cfg: FixctlConfig) -> GateOutcome:
    """Keep unfinished investigations editable. Commit the checkpoints under one state lock."""
    with reporting_transaction(store) as state:
        if state.stopped:
            return GateOutcome(False, (state.stopped["reason"],), next_action="stop")
        steps = steps_for_state(state, cfg)
        for step in (Step.REPRO, Step.DIAGNOSE, Step.SCOPE):
            if step not in steps or state.passed_gate(step):
                continue
            if step == Step.REPRO and state.conclusion is None:
                diagnosis = GATES[Step.DIAGNOSE](store, state, cfg)
                if not diagnosis.passed:
                    return diagnosis
                if (
                    not diagnosis.details.get("architecture_choice_needed")
                    and not store.path("scope.json").is_file()
                ):
                    return GateOutcome(False, ("missing scope.json",))
            result = run_done_gate(store, step, cfg, investigation=state)
            if not result.passed or result.next_action:
                return result
            if state.stopped:
                return GateOutcome(True, next_action="stop")
        return GateOutcome(True)


def run_done_gate(
    store: TicketStore,
    step: Step,
    cfg: FixctlConfig,
    *,
    idempotent: bool = True,
    investigation: TicketState | None = None,
) -> GateOutcome:
    """Execute the gate for `step`, enforce ordering prerequisites, update `state.json`, and manage budgets."""
    transaction = nullcontext(investigation) if investigation is not None else reporting_transaction(store)
    with transaction as state:
        sync_head(state)
        plan = decide(observe(store, state, cfg))
        _invalidate(state, plan)
        if (
            idempotent
            and step in (Step.INTAKE, Step.VERIFY, Step.EVIDENCE, Step.PUBLISH)
            and step in plan.passed
            and not plan.missing(step)
        ):
            return GateOutcome(True, details={"already_passed": True})
        if error := plan.prerequisite_error(step):
            return GateOutcome(False, (error,))
        outcome = GATES[step](store, state, cfg)
        if investigation is not None and outcome.next_action == "review_plan":
            return GateOutcome(True, next_action="review_plan")
        _record(store, state, cfg, step, outcome)
        if outcome.passed:
            _passed(store, state, cfg, step, outcome)
        else:
            _failed(store, state, cfg, step, outcome)

    if step == Step.PUBLISH and outcome.passed and cfg.governance.auto_harvest_on_publish:
        try:
            collect_harvest(store)
            promote_checklists(store, cfg.checklists_root)
        except Exception:
            pass
    return outcome


def _record(
    store: TicketStore, state: TicketState, cfg: FixctlConfig, step: Step, outcome: GateOutcome
) -> None:
    head_rec = state.head_sha if step in HEAD_BOUND and state.conclusion is None else None
    if step == Step.FIX and outcome.passed:
        risk = outcome.details.pop("risk")
        store.write_json("risk.json", risk)
        outcome.details["affected_packages"] = list(risk["affected_packages"])
        state.review_reasons = list(dict.fromkeys([*state.review_reasons, *risk["reasons"]]))
    if step == Step.EVIDENCE and not outcome.passed:
        state.facts.pop("issued_evidence", None)
    if outcome.passed and step == Step.REVIEW and state.conclusion is None:
        outcome.details["review_hashes"] = {
            r.file: _file_sha(store.path(r.file))
            for r in state.reviews
            if r.head == head_rec and r.round == outcome.details.get("round") and r.kind != "plan"
        }
    if step == Step.REPRO and facts_entry(store, cfg) == "facts-index.md":
        outcome.details["facts_entry"] = "facts-index.md"
    gate = GateRecord(
        step.value, outcome.passed, head_rec, utc_now(), list(outcome.reasons), dict(outcome.details)
    )
    state.gates.append(gate)
    state.facts.setdefault("delivery_events", []).append(
        dict(
            step=step.value,
            at=gate.at,
            head=state.head_sha,
            base=state.base_sha,
            revision=(state.active_revision or {}).get("id"),
            passed=outcome.passed,
            action=outcome.next_action,
        )
    )


def _attest_review(store: TicketStore, state: TicketState, outcome: GateOutcome) -> None:
    verified = state.passed_gate(Step.VERIFY, head=state.head_sha)
    digest = evidence_digest(store)
    if not verified or not digest or verified.details.get("evidence_digest") != digest:
        return
    for issue in state.reviews:
        if (
            issue.head != state.head_sha
            or issue.round != outcome.details.get("round")
            or issue.kind not in ("combined", "tests")
        ):
            continue
        audit = store.read_json(issue.file)
        if audit.get("verdict") == "approve" and audit.get("evidence_digest") == digest:
            state.gates.append(
                GateRecord(
                    "evidence", True, state.head_sha, utc_now(), details=approval(store, issue.file, digest)
                )
            )
            break


def _passed(
    store: TicketStore, state: TicketState, cfg: FixctlConfig, step: Step, outcome: GateOutcome
) -> None:
    state.reset_failure(step)
    if step in (Step.VERIFY, Step.EVIDENCE):
        state.facts.pop("issued_evidence", None)
    if step == Step.REVIEW and state.conclusion is None and cfg.verifier.verify_first:
        _attest_review(store, state, outcome)
    if step == Step.DIAGNOSE:
        state.facts["capacity_exceeded"] = bool(outcome.details.get("capacity_exceeded"))
    if step == Step.REPRO and "ac_freeze" in outcome.details:
        if not state.facts.get("ac_freeze"):
            _snapshot_oracle(store, state, cfg)
        state.facts["ac_freeze"] = outcome.details["ac_freeze"]
        if outcome.details.get("has_injected"):
            state.review_reasons.append("defect reproduction relies on an injected condition")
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
            state.review_reasons.append("multiple defect sites in scope")
    elif step == Step.FIX:
        state.facts.pop("rework_required_from_head", None)
        state.facts.pop("verify_failed_reasons", None)
        if outcome.details.get("head_sha"):
            state.head_sha = str(outcome.details["head_sha"])

        if state.active_revision:
            reasons = scope_changes(state, cfg)
            if reasons and state.active_revision.get("scope_head") != state.head_sha:
                state.active_revision["scope_head"] = state.head_sha
                state.active_revision["scope_reasons"] = reasons
                _reopen(state, Step.SCOPE, cfg)

    elif step == Step.PUBLISH:
        record_delivery(state)
        _complete(state)


def _failed(
    store: TicketStore, state: TicketState, cfg: FixctlConfig, step: Step, outcome: GateOutcome
) -> None:
    if outcome.next_action == "correct_plan":
        state.facts["plan_rejected_digest"] = _file_sha(store.path("scope.json"))
    elif step == Step.VERIFY and outcome.details.get("guard_broken") and state.active_revision:
        state.active_revision["scope_reasons"] = ["existing guard AC broke"]
        _reopen(state, Step.SCOPE, cfg)
    elif outcome.next_action == "rework_fix" or (
        step == Step.VERIFY
        and state.conclusion is None
        and outcome.next_action != "refresh_proof"
        and store.read_json("verify.json").get("head_sha") == state.head_sha
    ):
        state.facts["rework_required_from_head"] = state.head_sha
        if step in (Step.VERIFY, Step.EVIDENCE):
            state.facts["verify_failed_reasons"] = list(outcome.reasons)
        if step != Step.VERIFY:
            # Only a failed verification can be resolved by accepting the exact failed assertion.
            state.facts["review_escalated"] = True
            state.gates = [g for g in state.gates if not (g.step == "fix" and g.head == state.head_sha)]
        state.facts["delivery_events"][-1]["action"] = "rework_fix"
        attempts = int(state.facts.get("fix_reworks", 0)) + 1
        state.facts["fix_reworks"] = attempts
        if attempts > cfg.governance.max_fix_attempts:
            state.stop(
                StopReason.SECOND_FIX_FAILED,
                f"Exceeded max_fix_attempts ({cfg.governance.max_fix_attempts}) during {step.value} rework.",
            )
    elif outcome.next_action not in ("review_plan", "wait_review", "start_review"):
        fails = state.increment_failure(step)
        if fails >= cfg.governance.max_gate_failures:
            state.stop(
                StopReason.GATE_STUCK,
                f"Step `{step.value}` failed {fails} times (limit {cfg.governance.max_gate_failures}): "
                + "; ".join(outcome.reasons),
            )


def scope_changes(state: TicketState, cfg: FixctlConfig) -> list[str]:
    """Reconsider scope for migrations or changes outside the reviewed package set."""
    from fixctl.core.risk import MIGRATION_PATH_RE

    rev = state.active_revision or {}
    baseline = rev.get("baseline_head")
    if not baseline or not state.worktree:
        return ["missing revision baseline"]
    packages = set(rev.get("baseline_packages", []))
    reasons = []
    for path in changed_files(Path(state.worktree), baseline, state.head_sha):
        pkg = cfg.package_for_file(path)
        if MIGRATION_PATH_RE.search(path):
            reasons.append(f"migration changed: {path}")
        elif pkg.name not in packages and is_production_file(path, pkg.test_globs):
            reasons.append(f"package outside previous scope: {pkg.name}")
    return list(dict.fromkeys(reasons))


def start_revision(
    store: TicketStore, *, source: RevisionSource, summary: str, ref: str = ""
) -> dict[str, Any]:
    with store.transaction() as state:
        if state.active_revision:
            raise ValueError("Finish the active revision before opening another one")
        if state.conclusion or not state.head_sha or not state.passed_gate(Step.PUBLISH, head=state.head_sha):
            raise ValueError("Finish initial evidence review and publish before opening a revision")
        fix = state.passed_gate(Step.FIX, head=state.head_sha)
        state.active_revision = {
            "id": f"rev-{len(state.revisions) + 1}",
            "source": source.value,
            "ref": ref,
            "summary": summary,
            "baseline_head": state.head_sha,
            "opened_at": utc_now(),
            "baseline_packages": fix.details.get("affected_packages", []) if fix else [],
        }
        state.clear_stop()
        return state.active_revision


def escalate_revision(store: TicketStore, reason: str) -> dict[str, Any]:
    with store.transaction() as state:
        if not state.active_revision:
            raise ValueError("No active revision to escalate")
        state.active_revision["scope_reasons"] = [reason]
        state.clear_stop()
        _reopen(state, Step.SCOPE)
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
            first = next((Step(s) for s in order if s in targets), None)
            cascade = _reopen(state, first, cfg) if first else set()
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
    if clean_role not in ("reviewer", "fixer", "reproducer"):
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
        active = [x for x in leases if (_parse_iso_utc(str(x.get("expires_at", ""))) or now) > now]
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
