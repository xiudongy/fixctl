"""Adversarial step gates enforcing every production invariant in fixctl."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fixctl.core.acceptance import AcItem, adjudicate, freeze_snapshot, load_acs, verify_freeze
from fixctl.core.config import FixctlConfig, strip_dot_slash
from fixctl.core.evidence import (
    evidence_digest,
    gate_evidence,
    proof_error,
    publication_error,
    requires_proof,
    verification_error,
)
from fixctl.core.git_ops import (
    current_head,
    file_exists_at_sha,
    is_ancestor,
    is_dirty,
    is_production_file,
    verify_citation,
)
from fixctl.core.models import (
    TIER_RANK,
    GateOutcome,
    ReviewKind,
    RevisionTrack,
    Step,
    Tier,
    Verdict,
)
from fixctl.core.privacy import load_local_secrets, scan_privacy
from fixctl.core.risk import BUILTIN_RISK_PATTERNS, CONTRACT_PATH_RE, MIGRATION_PATH_RE
from fixctl.core.seals import seals_enforced, sha256_file, verify_file_seal, verify_head_seal
from fixctl.core.state import TicketState, TicketStore
from fixctl.core.test_quality import quality_blocked

VALID_SEVERITIES = frozenset({"critical", "high", "medium", "low", "note"})
VALID_MATRIX_STATUSES = frozenset({"checked", "ok", "na", "finding"})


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
    if state.tier == Tier.T1 and not state.facts.get("review_escalated"):
        return (ReviewKind.COMBINED,)
    return (ReviewKind.ATTACK, ReviewKind.TESTS)


def scope_plan_files(scope: dict[str, Any]) -> list[str]:
    """Return deduplicated normalized file paths listed in `scope.json`'s `fix_plan`."""
    raw_fp = scope.get("fix_plan")
    if not isinstance(raw_fp, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for site in raw_fp:
        if isinstance(site, dict) and site.get("file"):
            norm = strip_dot_slash(str(site["file"]).strip())
            if norm and norm not in seen:
                seen.add(norm)
                out.append(norm)
    return out


def _is_safe_new_relpath(raw_path: str) -> bool:
    if not raw_path or raw_path.startswith(("/", "\\")):
        return False
    norm = strip_dot_slash(raw_path)
    parts = norm.split("/")
    if any(p in ("", "..") for p in parts):
        return False
    return parts[0] not in (".git", ".fixctl")


def _scope_hits_risk_signal(scope: dict[str, Any], cfg: FixctlConfig) -> bool:
    """Detect high-risk paths, risk patterns, or multi-sibling hits directly from `scope.json`."""
    hits = scope.get("hits")
    same_fix_here = sum(
        1
        for h in (hits if isinstance(hits, list) else [])
        if isinstance(h, dict)
        and str(h.get("label", "")).lower() == "same"
        and str(h.get("action", "")).lower() == "fix_here"
    )
    if same_fix_here > 1:
        return True

    compiled_extra = {k: re.compile(v, re.I) for k, v in cfg.governance.extra_risk_patterns.items()}
    all_patterns = {**BUILTIN_RISK_PATTERNS, **compiled_extra}

    raw_fp = scope.get("fix_plan")
    for site in raw_fp if isinstance(raw_fp, list) else []:
        if not isinstance(site, dict):
            continue
        fpath = strip_dot_slash(str(site.get("file", "")).strip())
        if not fpath:
            continue
        # Align with analyze_risk(): risk keywords, contracts, and migrations apply to production files only,
        # never to test files (which routinely mention tokens, fetch, status, utc, etc.).
        if not is_production_file(fpath, cfg.package_for_file(fpath).test_globs):
            continue
        change = str(site.get("change", ""))
        if CONTRACT_PATH_RE.search(fpath) or MIGRATION_PATH_RE.search(fpath):
            return True
        probe = f"{fpath}\n{change}"
        if any(pat.search(probe) for pat in all_patterns.values()):
            return True
    return False


def plan_review_required(cfg: FixctlConfig, state: TicketState, store: TicketStore | None = None) -> bool:
    if state.tier == Tier.T0:
        return False
    if (
        store is None
        or state.tier in (Tier.T2, Tier.T3)
        or state.facts.get("l0_elimination_triggered")
        or state.facts.get("capacity_exceeded")
    ):
        return True
    scope = store.read_json("scope.json")
    if _scope_hits_risk_signal(scope, cfg):
        return True
    prod_files = {
        f for f in scope_plan_files(scope) if is_production_file(f, cfg.package_for_file(f).test_globs)
    }
    pkgs = {cfg.package_for_file(f).name for f in prod_files}
    return len(prod_files) > cfg.governance.size_review_files or len(pkgs) > 1


def _has_human_acceptance(state: TicketState, item: str) -> bool:
    target = item.strip().lower()
    ticket_prefix = f"{state.ticket.lower()} "
    for a in state.acceptances:
        val = str(a.get("item", "")).strip().lower()
        if val == target:
            return True
        if val.startswith(ticket_prefix) and val[len(ticket_prefix) :].strip() == target:
            return True
    return False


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

    if state.tier == Tier.T0:
        if state.conclusion is None:
            reasons.append("T0 ticket requires an explicit conclusion verdict")
        elif state.conclusion == Verdict.FIXED_ON_MAIN:
            # Verify `fixed_by_sha` is a true Git ancestor whenever conclusion.json or diagnosis.json exists
            conc = store.read_json("conclusion.json")
            diag = store.read_json("diagnosis.json")
            src = conc or diag
            fixed_sha = str(src.get("fixed_by_sha", "")).strip() if isinstance(src, dict) else ""
            if conc and not fixed_sha:
                reasons.append("conclusion.json for T0 fixed_on_main requires non-empty 'fixed_by_sha'")
            elif fixed_sha and state.base_sha and not is_ancestor(cfg.repo_root, fixed_sha, state.base_sha):
                reasons.append(
                    f"fixed_by_sha {fixed_sha[:10]} is not a Git ancestor of locked base {state.base_sha[:10]}"
                )
        return GateOutcome(passed=not reasons, reasons=tuple(reasons))

    items, ac_errors = load_acs(store)
    reasons.extend(ac_errors)
    if reasons:
        return GateOutcome(passed=False, reasons=tuple(reasons))

    if (frozen := state.facts.get("ac_freeze")) and (errors := verify_freeze(store, items, frozen)):
        return GateOutcome(False, tuple(errors))

    # Guard vs defect target_files collision check: catches frozen guards pinned to test files that will be edited
    defect_targets = {
        strip_dot_slash(f) for ac in items if ac.kind == "defect" and not ac.withdrawn for f in ac.target_files
    }
    if defect_targets:
        for ac in items:
            if ac.kind == "guard" and not ac.withdrawn and ac.target_files:
                overlap = sorted(defect_targets & {strip_dot_slash(f) for f in ac.target_files})
                if overlap:
                    reasons.append(
                        f"guard {ac.id} overlaps defect target_files ({', '.join(overlap)}); "
                        "split guard checks from files modified by the fix to prevent freeze deadlock"
                    )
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

    return check_baseline(store, state, cfg, items, store.read_json("verify.json"))


def check_baseline(
    store: TicketStore, state: TicketState, cfg: FixctlConfig, items: list[AcItem], verify: dict[str, Any]
) -> GateOutcome:
    """Apply the same baseline checks to frozen reproductions and disposable overlay preflights."""
    reasons: list[str] = []
    raw_base = verify.get("base")
    base_side: dict[str, Any] = raw_base if isinstance(raw_base, dict) else {}
    if not base_side or verify.get("base_sha") != state.base_sha:
        reasons.append(
            f"missing baseline verification on base {state.base_sha[:10]} "
            f"(run `fixctl verify {state.ticket} --side base`)"
        )
        return GateOutcome(passed=False, reasons=tuple(reasons))

    if error := verification_error(store, state, cfg, verify, items, base_only=True):
        return GateOutcome(
            False, (f"{error}. Correct the repro and rerun fixctl verify {state.ticket} --side base",)
        )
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
    snap["proof_digest"] = evidence_digest(store)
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
    if isinstance(pc, dict) and "capacity" in pc:
        cap = pc["capacity"]
        if (
            not isinstance(cap, dict)
            or any(type(cap.get(k)) is not int or cap[k] <= 0 for k in ("required", "limit"))
            or not isinstance(cap.get("measurement"), str)
            or not cap["measurement"].strip()
        ):
            reasons.append(
                "premise_check.capacity needs positive required and limit counts and a measurement"
            )
        elif cap["required"] > cap["limit"]:
            if not all(
                isinstance(pc.get(k), str) and pc[k].strip()
                for k in ("option_a_local", "option_b_architectural")
            ):
                reasons.append(
                    "Capacity exceeded. Compare option_a_local and option_b_architectural before coding"
                )
            else:
                details["capacity_exceeded"] = True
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
    if not reasons and isinstance(pc, dict) and (pc.get("elimination_viable") is True or details):
        details["premise_check"] = pc
        details["architecture_digest"] = sha256_file(store.path("diagnosis.json"))
        details["architecture_choice_needed"] = not architecture_accepted(store, state)

    return GateOutcome(passed=not reasons, reasons=tuple(reasons), details=details)


def architecture_accepted(store: TicketStore, state: TicketState) -> bool:
    path = store.path("diagnosis.json")
    digest = sha256_file(path) if path.is_file() else ""
    return bool(digest) and any(
        a.get("item") == "architecture" and a.get("diagnosis_digest") == digest
        for a in state.acceptances
    )


def pending_architecture(store: TicketStore, state: TicketState) -> bool:
    gate = state.passed_gate(Step.DIAGNOSE)
    digest = gate.details.get("architecture_digest") if gate else None
    return bool(digest) and (
        not architecture_accepted(store, state) or digest != sha256_file(store.path("diagnosis.json"))
    )


def gate_scope(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    reasons: list[str] = []
    items, ac_errors = load_acs(store)
    reasons.extend(ac_errors)
    reasons.extend(verify_freeze(store, items, state.facts.get("ac_freeze")))

    if pending_architecture(store, state):
        reasons.append("Current architecture decision required before scope")
    scope_path = store.path("scope.json")
    if scope_path.is_file():
        scope_bytes = len(scope_path.read_bytes())
        if scope_bytes > cfg.governance.scope_max_bytes:
            reasons.append(
                f"scope.json is {scope_bytes} bytes (limit {cfg.governance.scope_max_bytes} bytes); "
                "record decisions, target functions/files, and tests only — do not write prose code"
            )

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
            if site.get("new_file") is True:
                if not _is_safe_new_relpath(fpath):
                    reasons.append(f"fix_plan[{idx}]: new_file path {fpath!r} must be a clean relative repo path")
                elif file_exists_at_sha(cfg.repo_root, state.base_sha, fpath):
                    reasons.append(
                        f"fix_plan[{idx}]: {fpath!r} already exists at base {state.base_sha[:10]}; "
                        "remove new_file: true and cite exact line@sha"
                    )
                elif not str(site.get("change", "")).strip():
                    reasons.append(f"fix_plan[{idx}]: new_file entry requires non-empty 'change' description")
                continue
            ok, msg = verify_citation(cfg.repo_root, fpath, line, sha)
            if not ok:
                reasons.append(f"fix_plan[{idx}]: {msg}")

    # Check if any guard AC target_files conflict with files planned for edit in fix_plan
    planned_files = set(scope_plan_files(scope))
    for ac in items:
        if ac.kind == "guard" and not ac.withdrawn and ac.target_files:
            overlap = sorted(planned_files & {strip_dot_slash(f) for f in ac.target_files})
            if overlap and not _has_human_acceptance(state, ac.id):
                reasons.append(
                    f"guard {ac.id} pins file(s) scheduled for edit in fix_plan ({', '.join(overlap)}); "
                    "reopen repro or narrow guard scope"
                )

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

    # Validate optional parallel file-ownership shards (`shards: [{ id, files, contract?, tier? }]`)
    shards = scope.get("shards")
    if shards is not None:
        if not isinstance(shards, list):
            reasons.append("scope.json 'shards' must be a list of {id, files, ...} objects")
        else:
            seen_shard_ids: set[str] = set()
            file_owner: dict[str, str] = {}
            for idx, shard in enumerate(shards):
                if not isinstance(shard, dict):
                    reasons.append(f"scope.json shards[{idx}] must be an object")
                    continue
                sid = str(shard.get("id", "")).strip()
                if not sid:
                    reasons.append(f"scope.json shards[{idx}] missing non-empty 'id'")
                    continue
                if sid in seen_shard_ids:
                    reasons.append(f"scope.json duplicate shard id {sid!r}")
                    continue
                seen_shard_ids.add(sid)
                sfiles = shard.get("files")
                if not isinstance(sfiles, list) or not [f for f in sfiles if str(f).strip()]:
                    reasons.append(f"scope.json shard {sid!r} requires non-empty 'files' list")
                    continue
                for raw_sf in sfiles:
                    sf = strip_dot_slash(str(raw_sf).strip())
                    if not sf:
                        continue
                    prev_owner = file_owner.get(sf)
                    if prev_owner and prev_owner != sid:
                        reasons.append(
                            f"scope.json shards overlap on file {sf!r} (owned by both {prev_owner!r} and {sid!r}); "
                            "parallel shards must have strictly disjoint file ownership"
                        )
                    else:
                        file_owner[sf] = sid

    if reasons:
        return GateOutcome(passed=False, reasons=tuple(reasons))

    if plan_review_required(cfg, state, store):
        plan_reviews = [r for r in state.reviews if r.kind == ReviewKind.PLAN.value]
        if not plan_reviews or plan_reviews[-1].round <= state.facts.get("superseded_plan_round", 0):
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

    # Pre-review deterministic test-quality gate: catch tautologies, non-failing base tests,
    # unhandled rejections, and hygiene failures BEFORE launching expensive LLM reviewers.
    tq = store.read_json("test-quality.json")
    if not tq or tq.get("head_sha") != head:
        reasons.append(
            f"missing test-quality.json for head {head[:10]} (run `fixctl verify-tests {state.ticket}` before review)"
        )
    elif quality_blocked(tq):
        summary = ", ".join(
            str(f.get("code", "TQ")) for f in (tq.get("findings") or [])[:3] if isinstance(f, dict)
        )
        reasons.append(f"pre-review test-quality gate failed: {summary or 'incomplete result'}")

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
    matching = [
        r
        for r in state.reviews
        if r.head == head
        and r.kind in {k.value for k in kinds}
        and r.round > state.facts.get("superseded_round", 0)
    ]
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
        if data.get("review_id", rev.id) != rev.id or data.get("kind", rev.kind) != rev.kind:
            reasons.append(f"{rev.file} does not match the issued review")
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

        # Optional 5-axis adversarial matrix: backwards-compatible when omitted, but when provided
        # it must be a non-empty dict, every checked/ok axis requires concrete evidence, and at least
        # one axis must be actively evaluated (prevents empty `{}` or all-`na` evasion).
        if "matrix" in data and data.get("matrix") is not None:
            matrix = data.get("matrix")
            if not isinstance(matrix, dict) or not matrix:
                reasons.append(f"{rev.file} matrix must be a non-empty object mapping axis -> {{status, evidence}}")
            else:
                active_axes = 0
                for axis, entry in matrix.items():
                    if not isinstance(entry, dict):
                        reasons.append(f"{rev.file} matrix.{axis} must be an object with status and evidence")
                        continue
                    st_val = str(entry.get("status", "")).strip().lower()
                    if st_val not in VALID_MATRIX_STATUSES:
                        reasons.append(
                            f"{rev.file} matrix.{axis} invalid status {st_val!r} (expected {sorted(VALID_MATRIX_STATUSES)})"
                        )
                        continue
                    if st_val in ("checked", "ok", "finding"):
                        active_axes += 1
                    if st_val in ("checked", "ok") and not str(entry.get("evidence", "")).strip():
                        reasons.append(f"{rev.file} matrix.{axis} marked {st_val!r} requires concrete 'evidence'")
                if active_axes == 0:
                    reasons.append(f"{rev.file} matrix cannot mark every axis 'na' without checking any axis")

    if reasons:
        return GateOutcome(passed=False, reasons=tuple(reasons))

    if not actionable:
        return GateOutcome(passed=True, details={"round": current_round, "findings": 0})

    linked = [(rid, f) for rid, f in actionable if "ac" in f]
    if linked and state.tier != Tier.T0:
        active = {ac.id for ac in load_acs(store)[0] if not ac.withdrawn}
        if any(not isinstance(f["ac"], str) or f["ac"] not in active for _, f in linked):
            return GateOutcome(False, ("Invalid AC reference in review findings",))
        conflicts = tuple(f"Counterexample {rid}:{f.get('id')} for {f['ac']}" for rid, f in linked)
        return GateOutcome(False, conflicts, next_action="rework_fix")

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

    if any((verify.get(k) or {}).get("ran") is False for k in ("base", "fix")):
        return GateOutcome(
            False,
            ("Verification unavailable. Inspect lifecycle logs before retrying.",),
            next_action="refresh_proof",
        )
    if requires_proof(state) and (error := proof_error(store, state, cfg)):
        return GateOutcome(False, (error,), next_action="refresh_proof")
    rows = adjudicate(store, state, items, verify)

    accepted_failure = False
    guard_broken = False
    for row in rows:
        if row.ac.withdrawn or row.ac.unproven:
            continue
        if row.gaps:
            reasons.append(f"{row.ac.id}: {', '.join(row.gaps)}")
            continue
        if not row.met:
            # Guard ACs may be explicitly accepted by a human (`/fixctl accept AC-2` or `verify:AC-2`);
            # failing defect ACs require explicit `verify:AC-X` acceptance so `AC-1` / `AC-1 proof_level`
            # can never accidentally waive a broken defect proof.
            if _has_human_acceptance(state, f"verify:{row.ac.id}") or (
                row.ac.kind == "guard" and _has_human_acceptance(state, row.ac.id)
            ):
                accepted_failure |= row.fix_status == "fail"
                continue
            if row.ac.kind == "guard" and row.fix_status == "fail":
                guard_broken = True
            reasons.append(
                f"{row.ac.id} ({row.ac.kind}) not met: base={row.base_status}, fix={row.fix_status}"
            )

    exit_code = (verify.get("fix") or {}).get("exit_code")
    if requires_proof(state) and not reasons and exit_code != 0 and not (exit_code == 1 and accepted_failure):
        return GateOutcome(
            False, ("Fix command exited unsuccessfully despite AC statuses",), next_action="refresh_proof"
        )
    ci = store.read_json("ci.json")
    if ci and ci.get("head_sha") == state.head_sha and ci.get("status") == "fail":
        reasons.append("CI checks failed on current head")

    return GateOutcome(
        passed=not reasons,
        reasons=tuple(reasons),
        details={
            "guard_broken": guard_broken,
            "accepted_failure": accepted_failure,
            "evidence_digest": evidence_digest(store),
        },
    )


def gate_publish(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> GateOutcome:
    reasons: list[str] = []
    if error := publication_error(store, state, cfg):
        reasons.append(error)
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
    Step.EVIDENCE: gate_evidence,
    Step.PUBLISH: gate_publish,
}


def merge_tier(current: Tier, candidate: Tier) -> Tier:
    if current == Tier.T0:
        return Tier.T0
    return candidate if TIER_RANK[candidate] > TIER_RANK[current] else current
