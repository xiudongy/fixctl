"""Adversarial step gates enforcing every production invariant in fixctl."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fixctl.core.acceptance import evaluate_rows, freeze_snapshot, load_acs, verify_freeze
from fixctl.core.config import FixctlConfig
from fixctl.core.git_ops import current_head, is_dirty, verify_citation
from fixctl.core.models import (
    TIER_RANK,
    GateOutcome,
    GovernanceProfile,
    ReviewKind,
    RevisionTrack,
    Step,
    Tier,
)
from fixctl.core.privacy import load_local_secrets, scan_privacy
from fixctl.core.seals import seals_enforced, verify_file_seal, verify_head_seal
from fixctl.core.state import TicketState, TicketStore

VALID_SEVERITIES = frozenset({"critical", "high", "medium", "low", "note"})


def required_review_kinds(cfg: FixctlConfig, state: TicketState) -> tuple[ReviewKind, ...]:
    if state.tier == Tier.T0:
        return (ReviewKind.CONCLUSION,)
    if state.active_revision:
        track = RevisionTrack(str(state.active_revision.get("effective_track", "proof")))
        if track == RevisionTrack.LITE:
            return ()
        if track == RevisionTrack.UNIT and state.active_revision.get("no_ai_review"):
            return ()
        if track == RevisionTrack.UNIT:
            return (ReviewKind.RECHECK,)
    if cfg.governance.profile == GovernanceProfile.LEAN and state.tier == Tier.T1:
        return (ReviewKind.COMBINED,)
    return (ReviewKind.ATTACK, ReviewKind.TESTS)


def plan_review_required(cfg: FixctlConfig, state: TicketState) -> bool:
    if state.tier == Tier.T0:
        return False
    return not (cfg.governance.profile == GovernanceProfile.LEAN and state.tier == Tier.T1)


def _check_facts_limits(store: TicketStore, cfg: FixctlConfig) -> list[str]:
    p = store.path("facts.md")
    if not p.is_file():
        return []
    raw = p.read_bytes()
    lines = raw.decode("utf-8", errors="replace").splitlines()
    errs: list[str] = []
    if len(lines) > cfg.governance.facts_max_lines:
        errs.append(f"facts.md has {len(lines)} lines (limit {cfg.governance.facts_max_lines})")
    if len(raw) > cfg.governance.facts_max_bytes:
        errs.append(f"facts.md is {len(raw)} bytes (limit {cfg.governance.facts_max_bytes})")
    return errs


def _has_human_unproven_decision(state: TicketState, ac_id: str) -> bool:
    for d in reversed(state.decisions):
        if str(d.get("ac", "")).upper() == ac_id.upper() and d.get("limit") == "unproven":
            return d.get("reachable") is False
    return False


def gate_intake(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    reasons: list[str] = []
    preflight = store.read_json("preflight.json")
    if not preflight:
        reasons.append("missing preflight.json (run `fixctl intake <ticket>`)")
    if not state.base_sha:
        reasons.append("state.base_sha is empty")
    if state.tier != Tier.T0 and (not state.worktree or not Path(state.worktree).is_dir()):
        reasons.append(f"ticket worktree missing at {state.worktree!r}")
    return GateOutcome(passed=not reasons, reasons=tuple(reasons))


def gate_repro(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    reasons: list[str] = []
    reasons.extend(_check_facts_limits(store, cfg))

    if state.tier == Tier.T0:
        if state.conclusion is None:
            reasons.append("T0 ticket requires an explicit conclusion verdict")
        return GateOutcome(passed=not reasons, reasons=tuple(reasons))

    items, ac_errors = load_acs(store)
    reasons.extend(ac_errors)
    if reasons:
        return GateOutcome(passed=False, reasons=tuple(reasons))

    # Any unproven defect AC requires an explicit human decision (`fixctl decide <T> AC-X --limit unproven --reachable no`)
    for ac in items:
        if ac.kind == "defect" and ac.unproven and not _has_human_unproven_decision(state, ac.id):
            reasons.append(
                f"defect {ac.id} is marked unproven without a verified human decision "
                f"(`fixctl decide {state.ticket} {ac.id} --limit unproven --reachable no --reason ...`)"
            )
    if reasons:
        return GateOutcome(passed=False, reasons=tuple(reasons))

    verify = store.read_json("verify.json")
    raw_base = verify.get("base")
    base_side: dict[str, Any] = raw_base if isinstance(raw_base, dict) else {}
    if not base_side or verify.get("base_sha") != state.base_sha:
        reasons.append(
            f"missing baseline verification on base {state.base_sha[:10]} "
            f"(run `fixctl verify {state.ticket} --side base`)"
        )
        return GateOutcome(passed=False, reasons=tuple(reasons))

    raw_base_acs = base_side.get("acs")
    base_acs: dict[str, Any] = raw_base_acs if isinstance(raw_base_acs, dict) else {}
    for ac in items:
        if ac.withdrawn or ac.unproven:
            continue
        rec = base_acs.get(ac.id)
        got = rec.get("status") if isinstance(rec, dict) else "missing"
        if ac.kind == "defect" and got != "fail":
            reasons.append(f"defect {ac.id} must FAIL (RED) on base before fix, got {got!r}")
        elif ac.kind == "guard" and got != "pass":
            reasons.append(f"guard {ac.id} must PASS on base before fix, got {got!r}")

    if reasons:
        return GateOutcome(passed=False, reasons=tuple(reasons))

    snap = freeze_snapshot(store, items)
    has_injected = any(ac.kind == "defect" and ac.injected for ac in items)
    return GateOutcome(
        passed=True,
        details={"ac_freeze": snap, "has_injected": has_injected},
    )


def gate_diagnose(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    reasons: list[str] = []
    diag = store.read_json("diagnosis.json")
    if not diag:
        return GateOutcome(passed=False, reasons=("missing diagnosis.json",))

    if diag.get("base_sha") != state.base_sha:
        reasons.append(
            f"diagnosis.json base_sha ({str(diag.get('base_sha', ''))[:10]}) does not match current base {state.base_sha[:10]}"
        )

    fwd = diag.get("first_wrong_decision")
    if not isinstance(fwd, dict):
        reasons.append("diagnosis.json requires 'first_wrong_decision' object with file, line, sha, why")
    else:
        fpath = str(fwd.get("file", "")).strip()
        line = int(fwd.get("line", 0)) if str(fwd.get("line", "")).isdigit() else 0
        sha = str(fwd.get("sha", "")).strip() or state.base_sha
        why = str(fwd.get("why", "")).strip()
        if not fpath or not why:
            reasons.append("first_wrong_decision requires non-empty 'file' and 'why'")
        else:
            ok, msg = verify_citation(cfg.repo_root, fpath, line, sha)
            if not ok:
                reasons.append(msg)

    evidence = diag.get("evidence")
    if not isinstance(evidence, list) or not any(str(x).strip() for x in evidence):
        reasons.append("diagnosis.json requires at least one non-empty item in 'evidence'")

    affected = diag.get("affected_acs")
    if not isinstance(affected, list) or not affected:
        reasons.append("diagnosis.json requires non-empty 'affected_acs' list")

    # Optional L0 evidence-backed premise/elimination check: only triggers when concrete
    # repo evidence supports removing/replacing the broken dependency instead of patching locally.
    details: dict[str, Any] = {}
    pc = diag.get("premise_check")
    if isinstance(pc, dict) and pc.get("elimination_viable") is True:
        alt = str(pc.get("existing_alternative", "")).strip()
        opt_a = str(pc.get("option_a_local", "")).strip()
        opt_b = str(pc.get("option_b_architectural", "")).strip()
        if not alt:
            reasons.append(
                "diagnosis.json premise_check.elimination_viable=true requires concrete 'existing_alternative' evidence"
            )
        if not opt_a or not opt_b:
            reasons.append(
                "diagnosis.json premise_check.elimination_viable=true requires both 'option_a_local' and 'option_b_architectural'"
            )
        if not reasons:
            already_decided = any(
                str(a.get("item", "")).lower().startswith("architecture") for a in state.acceptances
            )
            details["premise_check"] = pc
            details["architecture_choice_needed"] = not already_decided

    return GateOutcome(passed=not reasons, reasons=tuple(reasons), details=details)


def gate_scope(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    reasons: list[str] = []
    items, ac_errors = load_acs(store)
    reasons.extend(ac_errors)
    reasons.extend(verify_freeze(store, items, state.facts.get("ac_freeze")))

    scope = store.read_json("scope.json")
    if not scope:
        return GateOutcome(passed=False, reasons=(*reasons, "missing scope.json"))

    fix_plan = scope.get("fix_plan")
    if not isinstance(fix_plan, list) or not fix_plan:
        reasons.append("scope.json requires non-empty 'fix_plan' list")
    else:
        for idx, site in enumerate(fix_plan):
            if not isinstance(site, dict):
                reasons.append(f"fix_plan[{idx}] must be an object")
                continue
            fpath = str(site.get("file", "")).strip()
            line = int(site.get("line", 0)) if str(site.get("line", "")).isdigit() else 0
            sha = str(site.get("sha", "")).strip() or state.base_sha
            if not fpath:
                reasons.append(f"fix_plan[{idx}] missing 'file'")
                continue
            ok, msg = verify_citation(cfg.repo_root, fpath, line, sha)
            if not ok:
                reasons.append(f"fix_plan[{idx}]: {msg}")

    hits = scope.get("hits")
    sibling_sites = 0
    if isinstance(hits, list):
        for idx, hit in enumerate(hits):
            if not isinstance(hit, dict):
                continue
            label = str(hit.get("label", "")).lower()
            action = str(hit.get("action", "")).lower()
            if label not in ("same", "related", "false_positive"):
                reasons.append(f"scope.json hits[{idx}] invalid label {label!r}")
            if label == "same" and action not in ("fix_here", "follow_up_issue"):
                reasons.append(
                    f"scope.json hits[{idx}] 'same' hit needs action 'fix_here' or 'follow_up_issue'"
                )
            if label == "same" and action == "fix_here":
                sibling_sites += 1

    if reasons:
        return GateOutcome(passed=False, reasons=tuple(reasons))

    if plan_review_required(cfg, state):
        plan_reviews = [r for r in state.reviews if r.kind == ReviewKind.PLAN.value]
        if not plan_reviews:
            return GateOutcome(
                passed=False,
                reasons=("independent plan review required before coding",),
                next_action="review_plan",
            )
        latest = plan_reviews[-1]
        if seals_enforced(cfg):
            ok_seal, seal_err = verify_file_seal(store, state, latest.file)
            if not ok_seal:
                return GateOutcome(passed=False, reasons=(seal_err,), next_action="rewrite_review")
        rev_data = store.read_json(latest.file)
        if not rev_data:
            return GateOutcome(
                passed=False,
                reasons=(f"plan review file {latest.file} missing or unreadable",),
                next_action="wait_review",
            )
        verdict = str(rev_data.get("verdict", "")).lower()
        if verdict != "approve":
            open_findings = [
                f for f in rev_data.get("findings", []) if isinstance(f, dict) and f.get("severity") != "note"
            ]
            return GateOutcome(
                passed=False,
                reasons=(
                    f"plan review {latest.id} returned verdict={verdict!r} with {len(open_findings)} open finding(s)",
                ),
                next_action="correct_plan",
            )

    return GateOutcome(
        passed=True,
        details={"sibling_sites": max(0, sibling_sites - 1)},
    )


def gate_fix(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    reasons: list[str] = []
    items, ac_errors = load_acs(store)
    reasons.extend(ac_errors)
    reasons.extend(verify_freeze(store, items, state.facts.get("ac_freeze")))

    wt = Path(state.worktree)
    if not wt.is_dir():
        return GateOutcome(passed=False, reasons=(f"worktree missing: {wt}",))

    if is_dirty(wt):
        reasons.append(
            "worktree has uncommitted changes; commit cleanly by file name before running done fix"
        )

    head = current_head(wt)
    if head == state.base_sha:
        reasons.append("no fix commit found (HEAD equals base_sha)")
    elif state.active_revision and head == state.active_revision.get("baseline_head"):
        reasons.append(
            f"revision {state.active_revision.get('id')} has no new commit beyond baseline_head {head[:10]}"
        )
    elif state.facts.get("rework_required_from_head") == head:
        reasons.append(f"review findings require a new fixer commit beyond {head[:10]}")

    if seals_enforced(cfg) and head != state.base_sha:
        ok_seal, seal_err = verify_head_seal(state, head)
        if not ok_seal:
            reasons.append(seal_err)

    risk = store.read_json("risk.json")
    if not risk or risk.get("head_sha") != head:
        reasons.append(f"missing risk.json for head {head[:10]} (run `fixctl risk {state.ticket}`)")

    related = store.read_json("related.json")
    if not related or related.get("head_sha") != head:
        reasons.append(f"missing related.json for head {head[:10]} (run `fixctl related {state.ticket}`)")
    elif not related.get("passed"):
        new_fails = related.get("new_failures") or []
        reasons.append(f"related regression tests failed on head: {', '.join(str(x) for x in new_fails[:5])}")

    if reasons:
        return GateOutcome(passed=False, reasons=tuple(reasons))

    recommended = Tier(str(risk.get("recommended_tier", "T1")))
    return GateOutcome(
        passed=True,
        details={
            "head_sha": head,
            "recommended_tier": recommended.value,
            "affected_packages": risk.get("affected_packages", []),
        },
    )


def _has_scoped_waiver(state: TicketState, gate: str, head: str | None, finding_id: str = "") -> bool:
    """Verify a human waiver matches the gate, current head (if scoped), and optional finding ID."""
    for w in state.waivers:
        if str(w.get("gate", "")).lower() != gate.lower():
            continue
        w_head = w.get("head_sha")
        if head and w_head and w_head != head:
            continue
        w_finding = str(w.get("finding", "")).strip()
        if w_finding and finding_id and w_finding != finding_id:
            continue
        return True
    return False


def gate_review(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    kinds = required_review_kinds(cfg, state)
    if not kinds:
        return GateOutcome(passed=True, details={"skipped_by_track": True})

    head = None if state.tier == Tier.T0 else state.head_sha
    matching = [r for r in state.reviews if r.head == head and r.kind in {k.value for k in kinds}]
    if not matching:
        return GateOutcome(
            passed=False,
            reasons=("no independent review issued for current head yet (run `fixctl next`)",),
            next_action="start_review",
        )

    current_round = max(r.round for r in matching)
    round_reviews = [r for r in matching if r.round == current_round]
    present_kinds = {r.kind for r in round_reviews}
    missing_kinds = [k.value for k in kinds if k.value not in present_kinds]
    if missing_kinds:
        return GateOutcome(
            passed=False,
            reasons=(f"missing required review kind(s): {', '.join(missing_kinds)}",),
            next_action="start_review",
        )

    reasons: list[str] = []
    # Pair each finding with its originating review_id to prevent cross-reviewer ID collisions
    actionable: list[tuple[str, dict[str, Any]]] = []
    for rev in round_reviews:
        if seals_enforced(cfg):
            ok_seal, seal_err = verify_file_seal(store, state, rev.file)
            if not ok_seal:
                reasons.append(seal_err)
                continue
        data = store.read_json(rev.file)
        if not data:
            reasons.append(f"review file {rev.file} is missing or invalid JSON")
            continue
        if head and data.get("head") != head:
            reasons.append(f"{rev.file} head ({str(data.get('head', ''))[:10]}) does not match {head[:10]}")
            continue
        verdict = str(data.get("verdict", "")).lower()
        if verdict not in ("approve", "changes_requested"):
            reasons.append(f"{rev.file} invalid verdict {verdict!r} (expected approve or changes_requested)")
            continue
        raw_findings = data.get("findings")
        if not isinstance(raw_findings, list):
            reasons.append(f"{rev.file} requires a 'findings' list")
            continue

        rev_actionable = 0
        for idx, f in enumerate(raw_findings):
            if not isinstance(f, dict):
                reasons.append(f"{rev.file} findings[{idx}] must be an object")
                continue
            sev = str(f.get("severity", "")).strip().lower()
            if sev not in VALID_SEVERITIES:
                reasons.append(
                    f"{rev.file} findings[{idx}] invalid severity {sev!r} (expected {sorted(VALID_SEVERITIES)})"
                )
                continue
            if sev != "note":
                rev_actionable += 1
                actionable.append((rev.id, f))

        if verdict == "changes_requested" and rev_actionable == 0:
            reasons.append(f"{rev.file} returned verdict='changes_requested' with zero actionable findings")

    if reasons:
        return GateOutcome(passed=False, reasons=tuple(reasons))

    if not actionable:
        return GateOutcome(passed=True, details={"round": current_round, "findings": 0})

    disp_file = f"dispositions-{current_round}.json"
    disp_data = store.read_json(disp_file)
    raw_disp_items = disp_data.get("items")
    disp_items: list[Any] = raw_disp_items if isinstance(raw_disp_items, list) else []

    by_scoped_id: dict[str, dict[str, Any]] = {}
    by_plain_id: dict[str, dict[str, Any]] = {}
    plain_counts: dict[str, int] = {}
    for _, f in actionable:
        fid = str(f.get("id", "")).strip()
        plain_counts[fid] = plain_counts.get(fid, 0) + 1

    for d in disp_items:
        if not isinstance(d, dict) or not d.get("finding"):
            continue
        key = str(d["finding"]).strip()
        if ":" in key:
            by_scoped_id[key] = d
        else:
            by_plain_id[key] = d

    needs_fix: list[str] = []
    for rev_id, f in actionable:
        fid = str(f.get("id", "")).strip()
        scoped = f"{rev_id}:{fid}"
        sev = str(f.get("severity", "medium")).lower()

        disp = by_scoped_id.get(scoped)
        if disp is None and plain_counts.get(fid, 0) == 1:
            disp = by_plain_id.get(fid)
        if disp is None:
            if plain_counts.get(fid, 0) > 1:
                reasons.append(
                    f"duplicate finding id {fid!r} across reviewers; use scoped key {scoped!r} in {disp_file}"
                )
            else:
                reasons.append(f"finding {fid} ({sev}) missing disposition in {disp_file}")
            continue

        action = str(disp.get("action", "")).lower()
        if action not in ("fix", "defer", "dispute"):
            reasons.append(f"finding {scoped}: invalid disposition action {action!r}")
            continue
        if action == "fix":
            if state.tier == Tier.T0:
                reasons.append(
                    f"T0 conclusion finding {scoped} cannot use 'fix' (no code step); update evidence or reclassify"
                )
            else:
                needs_fix.append(scoped)
        elif action == "defer" and sev in ("high", "critical"):
            if not _has_scoped_waiver(state, "review", head, fid):
                reasons.append(
                    f"finding {scoped} ({sev}) cannot be deferred without a verified human waiver "
                    f"(`fixctl waive {state.ticket} review --reason ...`)"
                )
        elif action == "dispute":
            if not str(disp.get("evidence", "")).strip():
                reasons.append(f"finding {scoped}: dispute requires concrete 'evidence'")
            elif sev in ("high", "critical") and not _has_scoped_waiver(state, "review", head, fid):
                reasons.append(
                    f"high/critical finding {scoped} disputed; fix it or request human waiver "
                    f"(`fixctl waive {state.ticket} review --reason ...`)"
                )

    if needs_fix:
        reasons.append(f"finding(s) marked 'fix' require a new fixer commit: {', '.join(needs_fix)}")
        return GateOutcome(passed=False, reasons=tuple(reasons), next_action="rework_fix")

    return GateOutcome(
        passed=not reasons,
        reasons=tuple(reasons),
        details={"round": current_round, "findings": len(actionable)},
    )


def gate_verify(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    if state.active_revision:
        track = RevisionTrack(str(state.active_revision.get("effective_track", "proof")))
        if track in (RevisionTrack.LITE, RevisionTrack.UNIT):
            return GateOutcome(passed=True, details={"skipped_by_track": track.value})

    reasons: list[str] = []
    items, ac_errors = load_acs(store)
    reasons.extend(ac_errors)
    reasons.extend(verify_freeze(store, items, state.facts.get("ac_freeze")))

    verify = store.read_json("verify.json")
    if not verify or verify.get("head_sha") != state.head_sha:
        return GateOutcome(
            passed=False,
            reasons=(
                *reasons,
                f"missing verify.json for head {state.head_sha[:10]} (run `fixctl verify {state.ticket}`)",
            ),
        )

    base_acs = (verify.get("base") or {}).get("acs") or {}
    fix_acs = (verify.get("fix") or {}).get("acs") or {}
    rows = evaluate_rows(items, base_acs, fix_acs)

    guard_broken = False
    for row in rows:
        if row.ac.withdrawn or row.ac.unproven:
            continue
        if not row.met:
            if row.ac.kind == "guard" and row.fix_status == "fail":
                guard_broken = True
            reasons.append(
                f"{row.ac.id} ({row.ac.kind}) not met: base={row.base_status}, fix={row.fix_status}"
            )

    ci = store.read_json("ci.json")
    if ci and ci.get("head_sha") == state.head_sha and ci.get("status") == "fail":
        reasons.append("CI checks failed on current head")

    return GateOutcome(
        passed=not reasons,
        reasons=tuple(reasons),
        details={"guard_broken": guard_broken},
    )


def gate_publish(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    reasons: list[str] = []
    extra_dirs = [
        p.resolve_path(cfg.repo_root) for p in cfg.packages if p.resolve_path(cfg.repo_root) != cfg.repo_root
    ]
    terms = load_local_secrets(cfg.repo_root, cfg.privacy.secret_env_files, extra_dirs=extra_dirs)

    for rel in ("render/pr_body.md", "render/issue_comment.md"):
        p = store.path(rel)
        if not p.is_file():
            reasons.append(f"missing {rel} (run `fixctl render {state.ticket}`)")
        else:
            hits = scan_privacy(p.read_text(encoding="utf-8"), terms, cfg.privacy.extra_patterns)
            if hits:
                reasons.append(f"privacy check blocked publish: detected {', '.join(hits)} in {rel}")

    published = store.read_json("published.json")
    if not published:
        reasons.append(f"missing published.json receipt (run `fixctl publish {state.ticket}`)")
    elif state.tier != Tier.T0 and published.get("head_sha") != state.head_sha:
        reasons.append(
            f"published.json is for {str(published.get('head_sha', ''))[:10]}, not current head {state.head_sha[:10]}"
        )

    return GateOutcome(passed=not reasons, reasons=tuple(reasons))


GATES = {
    Step.INTAKE: gate_intake,
    Step.REPRO: gate_repro,
    Step.DIAGNOSE: gate_diagnose,
    Step.SCOPE: gate_scope,
    Step.FIX: gate_fix,
    Step.REVIEW: gate_review,
    Step.VERIFY: gate_verify,
    Step.PUBLISH: gate_publish,
}


def merge_tier(current: Tier, candidate: Tier) -> Tier:
    if current == Tier.T0:
        return Tier.T0
    return candidate if TIER_RANK[candidate] > TIER_RANK[current] else current
