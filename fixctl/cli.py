"""Production CLI entry point for `fixctl`."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from fixctl import __version__
from fixctl.adapters.runtime import setup_runtime
from fixctl.adapters.stack import detect_repo_config
from fixctl.adapters.tracker import get_channel, get_forge, get_tracker, resolve_gh_env
from fixctl.adapters.verifier import run_verification
from fixctl.core.acceptance import load_acs, verify_freeze
from fixctl.core.config import CONFIG_FILENAME, FixctlConfig, find_repo_root, load_config, render_config_toml
from fixctl.core.context_pack import build_context_pack, build_ticket_summary, proof_summary
from fixctl.core.draft import review_draft
from fixctl.core.engine import (
    apply_verification_acceptance,
    compute_next,
    escalate_revision,
    issue_role_lease,
    list_role_leases,
    missing_prerequisites,
    rebase_ticket,
    resume_ticket,
    revoke_role_lease,
    run_done_gate,
    run_lint_gate,
    start_revision,
)
from fixctl.core.evidence import publication_error, requires_proof
from fixctl.core.gates import check_baseline, scope_plan_files
from fixctl.core.git_ops import (
    changed_files,
    check_branch_drift,
    current_head,
    ensure_worktree,
    is_git_repo,
    resolve_ref,
    run_git,
    run_worktree_setup,
)
from fixctl.core.harvest import aggregate_harvests, collect_harvest, method_hints, promote_checklists
from fixctl.core.hook import run_hook_from_stdin
from fixctl.core.label import compute_label
from fixctl.core.models import RevisionSource, RevisionTrack, Step, StopReason, Tier, Verdict
from fixctl.core.performance import import_usage, measure
from fixctl.core.publish import (
    evaluate_auto_merge_eligibility,
    evaluate_t0_issue_close,
    wait_for_ci,
)
from fixctl.core.related import run_related_tests
from fixctl.core.render import PrivacyBlockedError, render_ticket_outputs
from fixctl.core.risk import analyze_risk
from fixctl.core.scan import run_pattern_scan
from fixctl.core.scorecard import aggregate_scorecards, build_scorecard, cohorts, save_scorecard
from fixctl.core.seals import seals_enforced, sha256_file
from fixctl.core.state import TicketStore, normalize_ticket_id, utc_now
from fixctl.core.test_quality import quality_blocked, run_test_quality


def _out_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _load_ctx(repo: str | None) -> FixctlConfig:
    return load_config(Path(repo).resolve() if repo else None)


def _store(cfg: FixctlConfig, ticket: str) -> TicketStore:
    return TicketStore(ticket, cfg.tickets_root)


def _ensure_gitignore_entry(repo_root: Path, entry: str = ".fixctl/") -> bool:
    """Add `.fixctl/` to `.gitignore` if not already ignored. Returns True if modified."""
    gi = repo_root / ".gitignore"
    existing = gi.read_text(encoding="utf-8") if gi.is_file() else ""
    lines = [line.strip() for line in existing.splitlines()]
    if entry in lines or entry.rstrip("/") in lines:
        return False
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    gi.write_text(f"{existing}{prefix}{entry}\n", encoding="utf-8")
    return True


def _cmd_init(args: argparse.Namespace) -> int:
    start = Path(args.repo).resolve() if args.repo else Path.cwd().resolve()
    if not is_git_repo(start):
        print(f"error: {start} is not inside a git repository", file=sys.stderr)
        return 2
    root = find_repo_root(start)
    cfg_path = root / CONFIG_FILENAME
    if cfg_path.exists() and not args.force:
        print(f"error: {cfg_path} already exists (pass --force to overwrite)", file=sys.stderr)
        return 2
    cfg = detect_repo_config(root)
    cfg_path.write_text(render_config_toml(cfg), encoding="utf-8")
    added_gi = False if args.no_gitignore else _ensure_gitignore_entry(root)
    print(f"Initialized {cfg_path}")
    if added_gi:
        print(f"  updated {root / '.gitignore'} (+ .fixctl/)")
    print(f"  tracker={cfg.tracker.provider} forge={cfg.forge.provider} verifier={cfg.verifier.mode}")
    for pkg in cfg.packages:
        print(f"  package {pkg.name} ({pkg.path}): preset={pkg.preset} test_cmd={pkg.test_cmd or '<custom>'}")
    return 0


def _cmd_intake(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    if not is_git_repo(cfg.repo_root):
        print(f"error: {cfg.repo_root} is not a git repository", file=sys.stderr)
        return 2

    started = utc_now()
    tid = normalize_ticket_id(args.ticket)
    store = _store(cfg, tid)
    if store.exists() and not args.force:
        print(
            f"error: ticket {tid} already exists at {store.dir} (pass --force to re-initialize)",
            file=sys.stderr,
        )
        return 2

    title = args.title or ""
    issue_url = ""
    issue_body = ""
    if not args.offline and cfg.tracker.provider != "local":
        try:
            info = get_tracker(cfg).fetch_issue(args.ticket)
            tid = info.ticket
            store = _store(cfg, tid)
            if store.exists() and not args.force:
                print(
                    f"error: ticket {tid} already exists at {store.dir} (pass --force to re-initialize)",
                    file=sys.stderr,
                )
                return 2
            title = title or info.title
            issue_url = info.url
            issue_body = info.body
        except Exception as exc:
            if not args.title:
                print(f"error: failed to fetch issue from {cfg.tracker.provider}: {exc}", file=sys.stderr)
                return 1

    base_ref = args.base or f"origin/{cfg.default_branch}"
    base_sha = (
        resolve_ref(cfg.repo_root, base_ref)
        or resolve_ref(cfg.repo_root, cfg.default_branch)
        or current_head(cfg.repo_root)
    )

    branch = ""
    wt_str = ""
    head_sha = ""
    setup_ran = False
    duplicate_prs: list[dict[str, Any]] = []
    if not args.t0:
        branch = args.branch or f"fix/{tid.lower()}"
        if not args.offline and cfg.forge.provider != "local":
            forge = get_forge(cfg)
            finder = getattr(forge, "find_duplicate_prs", None)
            if callable(finder):
                raw_dups = finder(tid, branch)
                if isinstance(raw_dups, list):
                    duplicate_prs = raw_dups
            if duplicate_prs and getattr(args, "fail_on_duplicate_pr", False):
                urls = ", ".join(f"#{p['number']} ({p.get('url', '')})" for p in duplicate_prs[:3])
                print(
                    f"error: existing open PR(s) found for {tid}: {urls} "
                    "(reuse/coordinate with existing PR or omit --fail-on-duplicate-pr)",
                    file=sys.stderr,
                )
                return 1
        wt_path = ensure_worktree(
            cfg.repo_root, cfg.worktrees_root / tid, branch, base_sha, force_reset=bool(args.force)
        )
        if cfg.worktree_setup_cmd:
            sres = run_worktree_setup(wt_path, cfg.repo_root, cfg.worktree_setup_cmd)
            if sres.code != 0:
                print(
                    f"error: worktree_setup_cmd failed (exit {sres.code}): {sres.output[-400:]}",
                    file=sys.stderr,
                )
                return 1
            setup_ran = True
        wt_str = str(wt_path)
        head_sha = current_head(wt_path)

    with store.transaction() as state:
        if not store.exists():
            state.created_at = started
        state.facts.update(
            verifier=cfg.verifier.mode,
            cost=cfg.verifier.resolved_cost,
            environment_id=cfg.verifier.environment_id,
        )
        state.title = title or f"Bugfix {tid}"
        state.issue_ref = args.ticket
        state.base_sha = base_sha
        state.head_sha = head_sha
        state.branch = branch
        state.worktree = wt_str
        if args.t0:
            state.tier = Tier.T0
            state.conclusion = Verdict(args.t0)

    preflight = {
        "ticket": tid,
        "title": title or f"Bugfix {tid}",
        "issue_ref": args.ticket,
        "issue_url": issue_url,
        "issue_body": issue_body,
        "base_sha": base_sha,
        "default_branch": cfg.default_branch,
        "branch": branch,
        "worktree": wt_str,
        "worktree_setup_ran": setup_ran,
        "duplicate_prs": duplicate_prs,
        "packages": [p.name for p in cfg.packages],
        "captured_at": utc_now(),
    }
    if requires_proof(state):
        try:
            hints = method_hints(store, cfg)
            if hints:
                preflight["historical_setup_hints"] = hints
        except (OSError, ValueError, KeyError, TypeError):
            pass  # Knowledge is optional. Malformed older tickets must not block intake.
    store.write_json("preflight.json", preflight)
    outcome = run_done_gate(store, Step.INTAKE, cfg)
    if args.json:
        _out_json({**preflight, "gate": outcome.to_dict()})
    else:
        print(f"INTAKE OK: {tid}" + (" (gate passed)" if outcome.passed else " (gate failed)"))
        print(f"  base:     {base_sha[:12]}")
        if branch:
            print(f"  branch:   {branch}")
            print(f"  worktree: {wt_str}")
        else:
            print(f"  tier:     T0 ({args.t0})")
        print(f"  dir:      {store.dir}")
        for pr in duplicate_prs[:5]:
            print(
                f"  WARNING: existing open PR #{pr['number']} ({pr.get('branch', '')}): "
                f"{pr.get('url', '')} — {pr.get('title', '')}"
            )
        for r in outcome.reasons:
            print(f"  - {r}")
    return 0 if outcome.passed else 1


def _cmd_classify(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    verdict = Verdict(args.t0)
    with store.transaction() as state:
        state.tier = Tier.T0
        state.conclusion = verdict
        state.clear_stop()
    print(f"CLASSIFIED {store.ticket}: T0 ({verdict.value})")
    return 0


def _cmd_next(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    instr = compute_next(store, cfg)
    if args.json:
        _out_json(
            {
                "kind": instr.kind,
                "step": instr.step.value if instr.step else None,
                "actor": instr.actor,
                "tier": instr.tier.value,
                "action": instr.action,
                "session": instr.session,
                "review_id": instr.review_id,
                "step_file": instr.step_file,
                "result_file": instr.result_file,
                "brief": instr.brief,
                "agent_line": instr.agent_line,
                "parallel_tasks": list(instr.parallel_tasks),
                "stop_reason": instr.stop_reason.value if instr.stop_reason else None,
                "detail": instr.detail,
            }
        )
    else:
        sys.stdout.write(instr.format_text())
    return 1 if instr.kind == "ERROR" else 0


def _cmd_lint(args: argparse.Namespace) -> int:
    """Read-only dry-run gate precheck (zero state.json writes, zero failure-count penalty)."""
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    try:
        step = Step(args.step.strip().lower())
    except ValueError:
        print(f"error: unknown step {args.step!r}", file=sys.stderr)
        return 2
    outcome = run_lint_gate(store, step, cfg)
    if args.json:
        _out_json({"ticket": store.ticket, "step": step.value, "dry_run": True, **outcome.to_dict()})
    elif outcome.passed:
        print(f"LINT PASS: {store.ticket} {step.value}")
    else:
        print(f"LINT FAIL: {store.ticket} {step.value}")
        for r in outcome.reasons:
            print(f"  - {r}")
        if outcome.next_action:
            print(f"LINT NEXT: {outcome.next_action}")
    return 0 if outcome.passed else 1


def _cmd_summary(args: argparse.Namespace) -> int:
    """Print an ultra-compact orchestrator digest (verdicts + finding IDs only, no full prose)."""
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    state = store.read()
    digest = build_ticket_summary(store, state, cfg)
    if args.ac or args.failed:
        rec = store.read_json("verify.json")
        digest["proof_head"] = rec.get("head_sha")
        digest["proof_base"] = rec.get("base_sha")
        digest["observations"] = proof_summary(store, ac=args.ac, failed=args.failed)
    if args.json:
        _out_json(digest)
    else:
        print(
            f"SUMMARY {digest['ticket']} ({digest['tier']}) base={digest['base_sha']} head={digest['head_sha'] or '-'}"
        )
        print(
            f"  passed={','.join(digest['passed_steps']) or '-'} | "
            f"scope={digest['scope_bytes']}/{digest['scope_limit_bytes']}B"
        )
        if "observations" in digest:
            print(f"  verify.json base={digest['proof_base']} head={digest['proof_head']}")
            for row in digest["observations"]:
                print(f"  {row['ac']} {row['kind']} base={row['base']} fix={row['fix']} {row['detail']}")
                print(f"    logs: {', '.join(row['logs']) or 'see verify.json'}")
        if digest["test_quality"]:
            tq = digest["test_quality"]
            print(
                f"  verify-tests: passed={tq['passed']} hunk_killed={tq['hunk_killed']}/{tq['hunk_total']} "
                f"micro_survived={tq['micro_survived']}"
            )
        for r in digest["reviews"]:
            if r.get("status") == "pending":
                print(f"  review {r['id']}: pending")
            else:
                fids = ", ".join(f"{f['id']}({f['severity']})" for f in r.get("findings", []))
                print(
                    f"  review {r['id']}: {r.get('verdict')} ({r.get('actionable_count')} actionable"
                    + (f": {fids}" if fids else "")
                    + ")"
                )
        if digest["active_ticket_overlaps"]:
            for ov in digest["active_ticket_overlaps"]:
                print(f"  OVERLAP with {ov['ticket']}: {', '.join(ov['files'])}")
        if digest["stopped"]:
            print(f"  STOPPED: {digest['stopped'].get('reason')} — {digest['stopped'].get('detail', '')[:120]}")
    return 0


def _cmd_done(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    try:
        step = Step(args.step.strip().lower())
    except ValueError:
        print(f"error: unknown step {args.step!r}", file=sys.stderr)
        return 2
    outcome = run_done_gate(store, step, cfg)
    if args.json:
        _out_json({"ticket": store.ticket, "step": step.value, **outcome.to_dict()})
    elif outcome.passed:
        print(f"GATE PASS: {store.ticket} {step.value}")
    else:
        print(f"GATE FAIL: {store.ticket} {step.value}")
        for r in outcome.reasons:
            print(f"  - {r}")
        if outcome.next_action:
            print(f"GATE NEXT: {outcome.next_action}")
    if not args.json and outcome.details.get("facts_entry"):
        print("  Long facts preserved. Start with facts-index.md.")
    return 0 if outcome.passed else 1


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    if not store.exists():
        print(f"error: ticket {store.ticket} not found", file=sys.stderr)
        return 1
    state = store.read()
    label = compute_label(store, state)
    payload = {
        "ticket": state.ticket,
        "title": state.title,
        "classification": {
            "tier": state.tier.value,
            "verification_tier": None if state.tier == Tier.T0 else state.tier.value,
            "conclusion": state.conclusion.value if state.conclusion else None,
        },
        "base_sha": state.base_sha,
        "head_sha": state.head_sha,
        "branch": state.branch,
        "worktree": state.worktree,
        "stopped": state.stopped,
        "active_revision": state.active_revision,
        "seals_enforced": seals_enforced(cfg),
        "label": label.to_dict(),
    }
    if args.json:
        _out_json(payload)
    else:
        print(f"Ticket:   {state.ticket} — {state.title}")
        print(f"Tier:     {state.tier.value}" + (f" ({state.conclusion.value})" if state.conclusion else ""))
        print(f"Verdict:  {label.label}")
        print(f"Base:     {state.base_sha[:12]}  Head: {state.head_sha[:12] if state.head_sha else '-'}")
        if state.branch:
            print(f"Branch:   {state.branch}")
        if state.active_revision:
            print(
                f"Revision: {state.active_revision['id']} (track={state.active_revision['effective_track']})"
            )
        if state.stopped:
            print(f"Stopped:  {state.stopped['reason']} — {state.stopped.get('detail', '')}")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    state = store.read()
    if state.worktree and Path(state.worktree).is_dir():
        head = current_head(Path(state.worktree))
        if head != state.head_sha:
            with store.transaction() as st:
                st.head_sha = head
            state = store.read()
    if (
        requires_proof(state)
        and args.side != "base"
        and (missing := missing_prerequisites(state, Step.VERIFY, cfg))
    ):
        raise ValueError(f"Verification prerequisites pending: {', '.join(missing)}")
    rec = run_verification(store, state, cfg, side=args.side)
    gate_outcome = None
    if args.side == "both" and not missing_prerequisites(state, Step.VERIFY, cfg):
        gate_outcome = run_done_gate(store, Step.VERIFY, cfg, idempotent=False)

    if args.json:
        payload = dict(rec)
        if gate_outcome is not None:
            payload["gate"] = gate_outcome.to_dict()
        _out_json(payload)
    else:
        print(f"VERIFY ({args.side}) recorded -> {store.path('verify.json')}")
        for s in ("base", "fix"):
            entry = rec.get(s)
            if isinstance(entry, dict):
                acs = entry.get("acs") or {}
                summary = ", ".join(f"{k}={v.get('status')}" for k, v in sorted(acs.items()))
                print(
                    f"  {s:4s}: exit={entry.get('exit_code')} acs=[{summary[:240]}] log={entry.get('log', '-')}"
                )
        if rec.get("reused_base"):
            print("  note: reused verified base-side proof from prior run")
        if gate_outcome is not None:
            if gate_outcome.passed:
                print(f"GATE PASS: {store.ticket} verify")
            else:
                print(f"GATE FAIL: {store.ticket} verify")
                for r in gate_outcome.reasons:
                    print(f"  - {r}")
    # A single-side lifecycle probe records its outcome, even if startup failed.
    unavailable = [entry for side in ("base", "fix") if (entry := rec.get(side)) and not entry.get("ran")]
    if unavailable and (args.side == "both" or any(entry.get("error") for entry in unavailable)):
        return 1
    return 0 if (gate_outcome is None or gate_outcome.passed) else 1


def _cmd_risk(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    state = store.read()
    wt = Path(state.worktree)
    head = current_head(wt)
    if head != state.head_sha:
        with store.transaction() as st:
            st.head_sha = head
    scope = store.read_json("scope.json")
    siblings = sum(
        1
        for h in (scope.get("hits") or [])
        if isinstance(h, dict) and h.get("label") == "same" and h.get("action") == "fix_here"
    )
    ac_data = store.read_json("ac.json")
    injected = any(
        isinstance(i, dict) and i.get("kind") == "defect" and i.get("injected")
        for i in (ac_data.get("items") or [])
    )
    report = analyze_risk(
        wt, state.base_sha, head, cfg, injected_ac=injected, sibling_sites=max(0, siblings - 1)
    )
    store.write_json("risk.json", report.to_dict())
    if args.json:
        _out_json(report.to_dict())
    else:
        print(f"RISK: {store.ticket} -> recommended tier {report.recommended_tier.value}")
        print(
            f"  prod diff: {len(report.prod_files)} file(s), "
            f"+{report.prod_lines_added}/-{report.prod_lines_deleted} lines"
        )
        for r in report.reasons:
            print(f"  - {r}")
    return 0


def _cmd_related(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    state = store.read()
    wt = Path(state.worktree)
    head = current_head(wt)
    prior = store.read_json("related.json")
    if not args.fresh and prior and prior.get("head_sha") == head and prior.get("base_sha") == state.base_sha:
        if args.json:
            _out_json({**prior, "reused": True})
        else:
            print(
                f"RELATED (reused): passed={prior.get('passed')} "
                f"new_failures={len(prior.get('new_failures', []))}"
            )
        return 0 if prior.get("passed") else 1

    state.head_sha = head
    with measure(store, state, "related") as span:
        res = run_related_tests(cfg.repo_root, wt, state.base_sha, head, cfg)
        span["status"] = "ok" if res["passed"] else "failed"
    store.write_json("related.json", res)
    if args.json:
        _out_json(res)
    else:
        print(
            f"RELATED: passed={res['passed']} new_failures={len(res['new_failures'])} "
            f"preexisting={len(res['preexisting_failures'])}"
        )
        for nf in res["new_failures"]:
            print(f"  NEW FAIL: {nf}")
    return 0 if res["passed"] else 1


def _cmd_scan(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    state = store.read()
    res = run_pattern_scan(Path(state.worktree), state.base_sha, args.pattern, subpath=args.subpath or "")
    store.write_json("scan.json", res)
    if args.json:
        _out_json(res)
    else:
        print(
            f"SCAN: {res['total_hits']} hit(s) across {len(args.pattern)} pattern(s) -> {store.path('scan.json')}"
        )
    return 0


def _cmd_drift(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    state = store.read()
    wt = Path(state.worktree) if state.worktree and Path(state.worktree).is_dir() else cfg.repo_root
    watched: set[str] = set()
    if state.base_sha and state.head_sha and state.head_sha != state.base_sha:
        watched.update(changed_files(wt, state.base_sha, state.head_sha))
    watched.update(scope_plan_files(store.read_json("scope.json")))
    diag = store.read_json("diagnosis.json")
    fwd = diag.get("first_wrong_decision")
    if isinstance(fwd, dict) and fwd.get("file"):
        watched.add(str(fwd["file"]))

    res = check_branch_drift(
        cfg.repo_root,
        state.base_sha,
        cfg.default_branch,
        sorted(watched),
        fetch=bool(args.fetch),
        max_commits_behind=cfg.governance.drift_max_commits,
        fetch_env=resolve_gh_env(cfg) if args.fetch else None,
    )
    store.write_json("drift.json", res)
    if args.json:
        _out_json(res)
    elif res["drifted"]:
        print(
            f"DRIFT DETECTED: {state.ticket} base {state.base_sha[:10]} is {res['commits_behind']} commit(s) "
            f"behind {res['target_ref']} ({res['latest_sha'][:10]})"
        )
        if res["overlapping_files"]:
            print("  overlapping files: " + ", ".join(res["overlapping_files"]))
        for c in res["recent_commits"][:5]:
            print(f"  - {c}")
    else:
        print(
            f"DRIFT OK: {state.ticket} ({res['commits_behind']} commit(s) behind {res['target_ref']}, "
            "0 overlapping files)"
        )
    return 1 if res["drifted"] else 0


def _cmd_verify_tests(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    state = store.read()
    if state.worktree and Path(state.worktree).is_dir():
        head = current_head(Path(state.worktree))
        if head != state.head_sha:
            with store.transaction() as st:
                st.head_sha = head
            state = store.read()
    if args.preflight:
        if args.timeout or args.no_mutation:
            raise ValueError("--preflight uses the verifier timeout and cannot run mutation")
        items, errors = load_acs(store)
        errors.extend(verify_freeze(store, items, state.facts.get("ac_freeze")))
        if errors:
            raise ValueError("; ".join(errors))
        record = run_verification(store, state, cfg, side="base", preflight=True)
        outcome = check_baseline(store, state, cfg, items, record)
        _out_json({"preflight": True, "log": record["base"].get("log"), **outcome.to_dict()})
        return 0 if outcome.passed else 1
    with measure(store, state, "verify-tests") as span:
        res = run_test_quality(
            store,
            state,
            cfg,
            run_mutation=False if args.no_mutation else None,
            timeout_seconds=args.timeout if args.timeout else None,
        )
        res["blocking"] = quality_blocked(res)
        span["status"] = "failed" if res["blocking"] else "ok"
    if args.json:
        _out_json(res)
    else:
        mut = res.get("mutation") or {}
        preview = args.no_mutation and cfg.governance.verify_tests_mutation
        path = store.path("test-quality-preview.json" if preview else "test-quality.json")
        print(
            f"VERIFY-TESTS: {state.ticket} blocking={res['blocking']} "
            f"(tests={len(res['test_files'])}, base_fast_fail={res['base'].get('failed_fast')}, "
            f"mutants_killed={mut.get('killed', 0)}/{mut.get('total_hunks', 0)}) -> {path}"
        )
        for f in res.get("findings", []):
            print(f"  [{f['severity']}] {f['code']}: {f['detail']}")
    return 1 if res["blocking"] else 0


def _cmd_pack(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    state = store.read()
    if state.worktree and Path(state.worktree).is_dir():
        head = current_head(Path(state.worktree))
        if head != state.head_sha:
            with store.transaction() as st:
                st.head_sha = head
            state = store.read()
    res = build_context_pack(
        store,
        state,
        cfg,
        prev_head=args.prev_head or "",
        include_blind_safe_only=bool(args.blind),
    )
    if args.json:
        _out_json(res)
    else:
        print(
            f"PACK: {state.ticket} mode={res['delta_mode']} files={len(res['touched_files'])} "
            f"2hop_groups={len(res['two_hop_refs'])} checklists={len(res['checklists'])} -> {res['markdown_file']}"
        )
    return 0


def _cmd_stop(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    reason = StopReason(args.reason.strip().lower())
    with store.transaction() as state:
        state.stop(reason, args.detail or "")
    save_scorecard(store)
    print(f"STOPPED {store.ticket}: {reason.value}")
    return 0


def _cmd_resume(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    redo_steps = [Step(s.strip().lower()) for s in (args.redo or [])]
    applied_cmds: list[str] = []

    if args.reply:
        channel = get_channel(cfg)
        comment = channel.fetch_comment(args.reply)
        if not channel.is_human_author(comment.author, cfg.channel.agent_accounts):
            raise PermissionError(f"Reply author {comment.author!r} is not an authorized human account")
        for cmd in channel.parse_commands(comment.body, cfg.channel.human_command_prefix):
            if cmd.kind == "accept":
                with store.transaction() as state:
                    state.acceptances.append(
                        {
                            "item": cmd.target,
                            **_choice_scope(store, cmd.target),
                            "reason": cmd.reason,
                            "author": comment.author,
                            "ref": args.reply,
                            "at": utc_now(),
                        }
                    )
                    apply_verification_acceptance(store, state, cfg)
                applied_cmds.append(f"accept:{cmd.target}")
            elif cmd.kind == "decide":
                with store.transaction() as state:
                    state.decisions.append(
                        {
                            "ac": cmd.target,
                            "limit": cmd.options.get("limit"),
                            "reachable": cmd.options.get("reachable"),
                            "reason": cmd.reason,
                            "author": comment.author,
                            "ref": args.reply,
                            "at": utc_now(),
                        }
                    )
                applied_cmds.append(f"decide:{cmd.target}")
            elif cmd.kind == "redo":
                redo_steps.append(Step(cmd.target))
                applied_cmds.append(f"redo:{cmd.target}")
            elif cmd.kind == "revise":
                start_revision(
                    store,
                    cfg,
                    source=RevisionSource.REVIEW,
                    summary=cmd.reason,
                    ref=args.reply,
                    requested_track=RevisionTrack(cmd.target),
                    no_proof=bool(cmd.options.get("no_proof")),
                    no_ai_review=bool(cmd.options.get("no_ai_review")),
                )
                applied_cmds.append(f"revise:{cmd.target}")

    res = resume_ticket(store, reply_ref=args.reply or "", redo_steps=redo_steps, cfg=cfg)
    res["applied_commands"] = applied_cmds
    if args.json:
        _out_json(res)
    else:
        print(f"RESUMED {store.ticket} (reopened={res['reopened_steps']}, commands={applied_cmds})")
    return 0


def _cmd_revise(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    if args.escalate:
        rev = escalate_revision(store, args.escalate)
        print(f"REVISION ESCALATED: {rev['id']} -> track=full")
        return 0
    if not args.summary:
        print("error: --summary is required unless --escalate is passed", file=sys.stderr)
        return 2
    retest = [x.strip() for x in (args.retest or "").split(",") if x.strip()]
    rev = start_revision(
        store,
        cfg,
        source=RevisionSource(args.source),
        summary=args.summary,
        ref=args.ref or "",
        requested_track=RevisionTrack(args.track),
        retest=retest,
        no_proof=bool(args.no_proof),
        no_ai_review=bool(args.no_ai_review),
    )
    if args.json:
        _out_json(rev)
    else:
        print(
            f"REVISION OPENED: {rev['id']} (track={rev['effective_track']}, baseline={rev['baseline_head'][:10]})"
        )
    return 0


def _assert_human(cfg: FixctlConfig, author: str) -> None:
    channel = get_channel(cfg)
    if not channel.is_human_author(author, cfg.channel.agent_accounts):
        raise PermissionError(f"Author {author!r} is not permitted to perform human-only governance actions")


def _cmd_waive(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    author = args.author or os.environ.get("USER", "human")
    _assert_human(cfg, author)
    if args.gate.lower() != "review":
        print("error: only the 'review' gate may be waived", file=sys.stderr)
        return 2
    store = _store(cfg, args.ticket)
    with store.transaction() as state:
        state.waivers.append(
            {
                "gate": "review",
                "head_sha": state.head_sha,
                "finding": args.finding or "",
                "author": author,
                "reason": args.reason,
                "comment": args.comment or "",
                "at": utc_now(),
            }
        )
    print(
        f"WAIVER RECORDED: {store.ticket} review (head={state.head_sha[:10] if state.head_sha else 'n/a'}) by {author}"
    )
    return 0


def _choice_scope(store: TicketStore, item: str) -> dict[str, str]:
    path = store.path("diagnosis.json")
    if item == "architecture" and path.is_file():
        return {"diagnosis_digest": sha256_file(path)}
    return {}


def _cmd_accept(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    author = args.author or os.environ.get("USER", "human")
    _assert_human(cfg, author)
    store = _store(cfg, args.ticket)
    with store.transaction() as state:
        state.acceptances.append(
            {
                "item": args.item,
                **_choice_scope(store, args.item),
                "author": author,
                "reason": args.reason,
                "comment": args.comment or "",
                "at": utc_now(),
            }
        )
        apply_verification_acceptance(store, state, cfg)
    print(f"ACCEPTANCE RECORDED: {store.ticket} {args.item} by {author}")
    return 0


def _cmd_decide(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    author = args.author or os.environ.get("USER", "human")
    _assert_human(cfg, author)
    store = _store(cfg, args.ticket)
    with store.transaction() as state:
        state.decisions.append(
            {
                "ac": args.ac.upper(),
                "limit": args.limit,
                "reachable": args.reachable == "yes",
                "author": author,
                "reason": args.reason,
                "comment": args.comment or "",
                "at": utc_now(),
            }
        )
    print(f"DECISION RECORDED: {store.ticket} {args.ac.upper()} {args.limit}={args.reachable} by {author}")
    return 0


def _cmd_render(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    try:
        manifest = render_ticket_outputs(store, cfg)
    except PrivacyBlockedError as exc:
        print(f"PRIVACY BLOCKED: {exc}", file=sys.stderr)
        return 3
    if args.json:
        _out_json(manifest)
    else:
        print(f"RENDER OK: {store.ticket} -> label={manifest['label']} ({store.path('render/pr_body.md')})")
    return 0


def _cmd_publish(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    state = store.read()

    if args.draft_only or args.partial:
        if not (args.draft_only and args.partial) or args.allow_drift:
            raise ValueError("Use --draft-only --partial together, without --allow-drift")
        try:
            result = review_draft(store, cfg, dry_run=args.dry_run)
        except PrivacyBlockedError as exc:
            print(f"PRIVACY BLOCKED: {exc}", file=sys.stderr)
            return 3
        _out_json(result)
        return 0

    if not args.dry_run:
        missing = missing_prerequisites(state, Step.PUBLISH, cfg)
        if missing:
            print(
                f"error: cannot publish {state.ticket}; prerequisite gate(s) not passed: {', '.join(missing)}",
                file=sys.stderr,
            )
            return 1
        if error := publication_error(store, state, cfg):
            print(f"error: {error}. Run fixctl next {state.ticket}", file=sys.stderr)
            return 1
        if state.tier != Tier.T0 and (not state.head_sha or state.head_sha == state.base_sha):
            print("error: cannot publish code fix with no commit beyond base_sha", file=sys.stderr)
            return 1
        if (
            state.tier != Tier.T0
            and cfg.governance.drift_check
            and not getattr(args, "allow_drift", False)
            and state.worktree
            and Path(state.worktree).is_dir()
        ):
            watched = changed_files(Path(state.worktree), state.base_sha, state.head_sha)
            drift = check_branch_drift(
                cfg.repo_root,
                state.base_sha,
                cfg.default_branch,
                watched,
                fetch=cfg.forge.provider != "local",
                max_commits_behind=cfg.governance.drift_max_commits,
                fetch_env=resolve_gh_env(cfg) if cfg.forge.provider != "local" else None,
            )
            store.write_json("drift.json", drift)
            if drift["drifted"]:
                detail = (
                    f"{drift['target_ref']} moved {drift['commits_behind']} commit(s) ahead of base "
                    f"{state.base_sha[:10]} touching overlapping file(s): "
                    f"{', '.join(drift['overlapping_files']) or '(commit threshold exceeded)'}."
                )
                with store.transaction() as st:
                    st.facts["publish_drift_blocked_at"] = utc_now()
                    st.stop(StopReason.STALE_BASE, detail)
                save_scorecard(store)
                print(f"STOPPED ({StopReason.STALE_BASE.value}): {detail}", file=sys.stderr)
                for c in drift.get("recent_commits", [])[:5]:
                    print(f"  - {c}", file=sys.stderr)
                return 1

    try:
        manifest = render_ticket_outputs(store, cfg)
    except PrivacyBlockedError as exc:
        print(f"PRIVACY BLOCKED: {exc}", file=sys.stderr)
        return 3

    pr_body = store.path("render/pr_body.md").read_text(encoding="utf-8")
    issue_comment = store.path("render/issue_comment.md").read_text(encoding="utf-8")

    if args.dry_run:
        print(f"DRY RUN PUBLISH: {state.ticket} label={manifest['label']} branch={state.branch or 'n/a'}")
        return 0

    forge = get_forge(cfg)
    tracker = get_tracker(cfg)
    pr_url = ""
    pr_number = 0
    ci_status = "local_skipped"
    merge_status = "skipped_policy"
    merge_detail = ""
    merged = False
    issue_closed = False
    issue_close_reason = ""
    no_auto_merge = bool(getattr(args, "no_auto_merge", False))

    if state.tier != Tier.T0:
        report = compute_label(store, state)
        eligible, eligibility_detail = evaluate_auto_merge_eligibility(
            store,
            state,
            report,
            cfg,
            no_auto_merge=no_auto_merge,
            allow_drift=bool(getattr(args, "allow_drift", False)),
        )
        merge_detail = eligibility_detail
        pr_draft = False if eligible else cfg.forge.draft_pr

        forge.push_branch(Path(state.worktree), state.branch)
        pr = forge.create_or_update_pr(
            state.branch,
            cfg.default_branch,
            f"fix({state.ticket}): {state.title}",
            pr_body,
            draft=pr_draft,
        )
        if eligible and pr.draft and pr.number > 0:
            forge.mark_pr_ready(pr.number)
        pr_url = pr.url
        pr_number = pr.number
        with measure(store, state, "ci.read") as span:
            ci = forge.read_ci(state.head_sha)
            span["status"] = ci.status
        ci_status = ci.status
        store.write_json("ci.json", {"head_sha": ci.head_sha, "status": ci.status, "checks": list(ci.checks)})

        if eligible:
            if cfg.forge.auto_merge == "github-auto":
                if ci.status == "fail":
                    merge_status = "blocked_ci"
                    merge_detail = "CI checks failed on current head"
                else:
                    mres = forge.merge_pr(
                        pr_number,
                        method=cfg.forge.merge_method,
                        delete_branch=cfg.forge.delete_branch_on_merge,
                        auto=True,
                    )
                    merge_status = mres.action
                    merge_detail = mres.detail
                    merged = mres.merged
            elif cfg.forge.auto_merge == "merge":
                if cfg.forge.auto_merge_require_ci and cfg.forge.provider != "local":
                    with measure(store, state, "ci.wait") as span:
                        ci = wait_for_ci(
                            forge,
                            state.head_sha,
                            initial=ci,
                            timeout_seconds=cfg.forge.auto_merge_ci_timeout_seconds,
                        )
                        span["status"] = ci.status
                    ci_status = ci.status
                    store.write_json(
                        "ci.json", {"head_sha": ci.head_sha, "status": ci.status, "checks": list(ci.checks)}
                    )
                    if ci.status != "pass":
                        merge_status = "blocked_ci"
                        merge_detail = f"CI status is {ci.status!r} (auto_merge_require_ci=true)"
                    else:
                        mres = forge.merge_pr(
                            pr_number,
                            method=cfg.forge.merge_method,
                            delete_branch=cfg.forge.delete_branch_on_merge,
                            auto=False,
                        )
                        merge_status = mres.action
                        merge_detail = mres.detail
                        merged = mres.merged
                elif ci.status == "fail":
                    merge_status = "blocked_ci"
                    merge_detail = "CI checks failed on current head"
                else:
                    mres = forge.merge_pr(
                        pr_number,
                        method=cfg.forge.merge_method,
                        delete_branch=cfg.forge.delete_branch_on_merge,
                        auto=False,
                    )
                    merge_status = mres.action
                    merge_detail = mres.detail
                    merged = mres.merged

            if merged and cfg.tracker.close_issue_on_merge:
                issue_ref = state.issue_ref or state.ticket
                if cfg.tracker.provider == "local":
                    tracker.close_issue(issue_ref, reason="completed")
                    issue_closed = True
                    issue_close_reason = "completed"
                else:
                    # On GitHub, `Closes #<num>` normally closes the issue atomically on default-branch merge;
                    # verify and close as fallback only if still open after a confirmed merge.
                    try:
                        info = tracker.fetch_issue(issue_ref)
                        if info.state == "open":
                            tracker.close_issue(issue_ref, reason="completed")
                        issue_closed = True
                        issue_close_reason = "completed"
                    except Exception:
                        pass

    receipt = tracker.post_comment(state.issue_ref or state.ticket, issue_comment)

    if state.tier == Tier.T0:
        should_close, t0_reason, t0_detail = evaluate_t0_issue_close(
            state, cfg, no_auto_merge=no_auto_merge
        )
        merge_detail = t0_detail
        if should_close:
            tracker.close_issue(state.issue_ref or state.ticket, reason=t0_reason)
            issue_closed = True
            issue_close_reason = t0_reason

    published = {
        "ticket": state.ticket,
        "head_sha": state.head_sha,
        "label": manifest["label"],
        "pr_number": pr_number,
        "pr_url": pr_url,
        "comment_url": receipt.url,
        "ci_status": ci_status,
        "merge_status": merge_status,
        "merge_detail": merge_detail,
        "merged": merged,
        "issue_closed": issue_closed,
        "issue_close_reason": issue_close_reason,
        "closes_issue": manifest.get("closes_issue", ""),
        "published_at": utc_now(),
    }
    store.write_json("published.json", published)
    outcome = run_done_gate(store, Step.PUBLISH, cfg)
    if args.json:
        _out_json({**published, "gate": outcome.to_dict()})
    else:
        print(f"PUBLISHED: {state.ticket} ({manifest['label']})")
        if pr_url:
            print(f"  PR:      {pr_url}")
        if merge_status != "skipped_policy":
            print(f"  Merge:   {merge_status}" + (f" ({merge_detail})" if merge_detail else ""))
        if issue_closed:
            print(f"  Issue:   closed ({issue_close_reason})")
        print(f"  Comment: {receipt.url}")
        if outcome.passed:
            print(f"GATE PASS: {state.ticket} publish (DONE)")
        else:
            print(f"GATE FAIL: {state.ticket} publish")
            for r in outcome.reasons:
                print(f"  - {r}")
    return 0 if outcome.passed else 1


def _cmd_harvest(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    if args.all:
        agg = aggregate_harvests(cfg.tickets_root)
        _out_json(agg)
        return 0
    if not args.ticket:
        print("error: provide <ticket> or --all", file=sys.stderr)
        return 2
    store = _store(cfg, args.ticket)
    res = collect_harvest(store)
    if getattr(args, "promote_checklists", False):
        res["promoted_checklists"] = promote_checklists(store, cfg.checklists_root)
    _out_json(res)
    return 0 if res.get("valid", True) else 1


def _cmd_usage(args: argparse.Namespace) -> int:
    store = _store(_load_ctx(args.repo), args.ticket)
    count = import_usage(store, sys.stdin)
    save_scorecard(store)
    _out_json({"ticket": store.ticket, "added": count})
    return 0


def _cmd_scorecard(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    if args.all:
        rows = aggregate_scorecards(cfg.tickets_root, last=args.last, timeline=args.timeline)
        if args.cohorts:
            _out_json(cohorts(rows))
        elif args.json or args.timeline:
            _out_json(rows)
        else:
            for r in rows:
                print(
                    f"{r['ticket']:10s}  tier={r['tier']:2s}  label={r['label']:24s}  "
                    f"fails={r['failed_gate_count']}  rework={r['rework_count']}  sec={r['elapsed_seconds']}"
                )
        return 0
    if not args.ticket:
        print("error: provide <ticket> or --all", file=sys.stderr)
        return 2
    if args.last is not None or args.cohorts:
        raise ValueError("--last and --cohorts require --all")
    card = build_scorecard(_store(cfg, args.ticket), timeline=args.timeline)
    _out_json(card)
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    root = find_repo_root(Path(args.repo).resolve() if args.repo else Path.cwd().resolve())
    res = setup_runtime(args.runtime, root, scope=args.scope)
    if args.json:
        _out_json(res)
    else:
        print(f"Configured {res['runtime']} ({res['scope']} scope):")
        for k, v in res.items():
            if k not in ("runtime", "scope"):
                print(f"  {k}: {v}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    in_git = is_git_repo(cfg.repo_root)
    has_cfg = (cfg.repo_root / CONFIG_FILENAME).is_file()
    ignored_fixctl = in_git and run_git(cfg.repo_root, "check-ignore", "-q", ".fixctl/tickets").code == 0
    has_gh = bool(shutil.which("gh"))
    has_docker = bool(shutil.which("docker"))

    problems: list[str] = []
    if not in_git:
        problems.append("not inside a git repository")
    if not has_cfg:
        problems.append(f"missing {CONFIG_FILENAME} (run `fixctl init`)")
    if in_git and not ignored_fixctl:
        problems.append(".fixctl/ is not ignored by .gitignore")
    if cfg.tracker.provider == "github" and not has_gh:
        problems.append("tracker.provider=github requires `gh` CLI on PATH")
    if cfg.verifier.mode == "ephemeral" and "docker" in cfg.verifier.up and not has_docker:
        problems.append("verifier.mode=ephemeral uses docker, but `docker` is not on PATH")
    worktree_non_ascii = not str(cfg.worktrees_root).isascii()
    if worktree_non_ascii:
        problems.append(
            f"worktrees_root ({cfg.worktrees_root}) contains non-ASCII characters; "
            "set project.worktree_dir to an ASCII path to prevent toolchain false positives"
        )

    checks = {
        "fixctl_version": __version__,
        "git_repo": in_git,
        "config_file": has_cfg,
        "fixctl_gitignored": ignored_fixctl,
        "git_bin": bool(shutil.which("git")),
        "gh_bin": has_gh,
        "rg_bin": bool(shutil.which("rg")),
        "docker_bin": has_docker,
        "tracker": cfg.tracker.provider,
        "forge": cfg.forge.provider,
        "auto_merge": cfg.forge.auto_merge,
        "auto_merge_max_tier": cfg.forge.auto_merge_max_tier,
        "close_issue_on_merge": cfg.tracker.close_issue_on_merge,
        "close_t0_issue": cfg.tracker.close_t0_issue,
        "verifier_mode": cfg.verifier.mode,
        "workflow": "adaptive",
        "verification_order": "verify_first" if cfg.verifier.verify_first else "review_first",
        "seals_enforced": seals_enforced(cfg),
        "worktree_setup_cmd": bool(cfg.worktree_setup_cmd),
        "worktree_ascii_path": not worktree_non_ascii,
        "scope_max_bytes": cfg.governance.scope_max_bytes,
        "max_plan_rechecks": cfg.governance.max_plan_rechecks,
        "packages": [{"name": p.name, "path": p.path, "preset": p.preset} for p in cfg.packages],
        "problems": problems,
    }
    if args.json:
        _out_json(checks)
    else:
        print(f"fixctl doctor v{__version__}")
        for k, v in checks.items():
            if k not in ("packages", "problems"):
                print(f"  {k:20s}: {v}")
        print(
            f"  packages ({len(cfg.packages)}): " + ", ".join(f"{p.name}[{p.preset}]" for p in cfg.packages)
        )
        if problems:
            print("  problems:")
            for prob in problems:
                print(f"    - {prob}")
    return 0 if not problems else 1


def _cmd_rebase(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    res = rebase_ticket(store, cfg, onto_ref=args.onto or "", fetch=not args.no_fetch)
    if args.json:
        _out_json(res)
    elif res.get("ok"):
        if res.get("rebased"):
            print(
                f"REBASE OK: {store.ticket} base {str(res.get('from_base', ''))[:10]} -> "
                f"{str(res.get('base_sha', ''))[:10]} | head -> {str(res.get('head_sha', ''))[:10]}"
            )
        else:
            print(f"REBASE NO-OP: {store.ticket} already at {str(res.get('base_sha', ''))[:10]}")
    else:
        print(f"REBASE FAILED: {store.ticket}: {res.get('error', '')}", file=sys.stderr)
        for cf in res.get("conflicts") or []:
            print(f"  conflict: {cf}", file=sys.stderr)
    return 0 if res.get("ok") else 1


def _cmd_lease(args: argparse.Namespace) -> int:
    cfg = _load_ctx(args.repo)
    store = _store(cfg, args.ticket)
    if args.list:
        leases = list_role_leases(store)
        if args.json:
            _out_json({"ticket": store.ticket, "leases": leases})
        else:
            for item in leases:
                print(
                    f"{item.get('id')} role={item.get('role')} file={item.get('file') or '*'} "
                    f"session={item.get('session_id') or '*'} expires={item.get('expires_at')}"
                )
        return 0
    if args.revoke:
        removed = revoke_role_lease(store, args.revoke)
        if args.json:
            _out_json({"ticket": store.ticket, "revoked": removed, "target": args.revoke})
        else:
            print(f"LEASE {'REVOKED' if removed else 'NOT FOUND'}: {args.revoke}")
        return 0
    if not args.role:
        print("error: specify a role (e.g. reviewer), --list, or --revoke <id>", file=sys.stderr)
        return 2
    lease = issue_role_lease(
        store,
        args.role,
        session_id=args.session or "",
        target_file=args.file or "",
        ttl_seconds=args.ttl,
    )
    if args.json:
        _out_json(lease)
    else:
        print(
            f"LEASE ISSUED: {lease['id']} role={lease['role']} file={lease['file'] or '*'} "
            f"expires={lease['expires_at']}"
        )
    return 0


def _cmd_hook(args: argparse.Namespace) -> int:
    root = Path(args.repo).resolve() if args.repo else None
    return run_hook_from_stdin(repo_root=root)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fixctl",
        description="Deterministic, language-agnostic production bugfix control plane for coding agents.",
    )
    parser.add_argument("--version", action="version", version=f"fixctl {__version__}")
    parser.add_argument("--repo", default=None, help="Path to target git repository (default: cwd)")

    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Auto-detect repo topology/stacks and write .fixctl.toml")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing .fixctl.toml")
    p_init.add_argument("--no-gitignore", action="store_true", help="Do not add .fixctl/ to .gitignore")
    p_init.set_defaults(func=_cmd_init)

    p_in = sub.add_parser("intake", help="Initialize ticket directory, lock base, create isolated worktree")
    p_in.add_argument("ticket", help="Issue number, URL, or ticket ID (e.g. #418, GH-418)")
    p_in.add_argument("--title", default="", help="Override ticket title")
    p_in.add_argument("--base", default="", help="Explicit base git ref/SHA")
    p_in.add_argument("--branch", default="", help="Explicit fix branch name")
    p_in.add_argument("--offline", action="store_true", help="Skip remote tracker fetch")
    p_in.add_argument("--force", action="store_true", help="Re-initialize an existing ticket or reset branch")
    p_in.add_argument(
        "--fail-on-duplicate-pr",
        action="store_true",
        help="Fail intake if an open PR already exists for this issue or branch",
    )
    p_in.add_argument(
        "--t0", choices=[v.value for v in Verdict], default=None, help="Classify as T0 non-code conclusion"
    )
    p_in.add_argument("--json", action="store_true")
    p_in.set_defaults(func=_cmd_intake)

    p_cls = sub.add_parser("classify", help="Reclassify an existing ticket as T0 non-code conclusion")
    p_cls.add_argument("ticket")
    p_cls.add_argument("--t0", choices=[v.value for v in Verdict], required=True)
    p_cls.set_defaults(func=_cmd_classify)

    p_next = sub.add_parser("next", help="Print the next deterministic step, actor, and brief")
    p_next.add_argument("ticket")
    p_next.add_argument("--json", action="store_true")
    p_next.set_defaults(func=_cmd_next)

    p_done = sub.add_parser("done", help="Run the verification gate for a step")
    p_done.add_argument("ticket")
    p_done.add_argument("step", choices=[s.value for s in Step])
    p_done.add_argument("--json", action="store_true")
    p_done.set_defaults(func=_cmd_done)

    p_lint = sub.add_parser(
        "lint",
        help="Dry-run step gate validation without mutating state.json or incrementing failure counts",
    )
    p_lint.add_argument("ticket")
    p_lint.add_argument("step", choices=[s.value for s in Step])
    p_lint.add_argument("--json", action="store_true")
    p_lint.set_defaults(func=_cmd_lint)

    p_sum = sub.add_parser(
        "summary",
        help="Compact orchestrator digest (verdicts, finding IDs, scope size, test quality, ticket overlaps)",
    )
    p_sum.add_argument("ticket")
    p_sum.add_argument("--json", action="store_true")
    p_sum.add_argument("--ac", help="Inspect an AC with local evidence paths")
    p_sum.add_argument("--failed", action="store_true", help="Show unmet ACs only")
    p_sum.set_defaults(func=_cmd_summary)

    p_st = sub.add_parser("status", help="Inspect ticket classification, gates, and verdict preview")
    p_st.add_argument("ticket")
    p_st.add_argument("--json", action="store_true")
    p_st.set_defaults(func=_cmd_status)

    p_ver = sub.add_parser("verify", help="Run frozen ACs on base and/or fix using configured verifier")
    p_ver.add_argument("ticket")
    p_ver.add_argument("--side", choices=["base", "fix", "both"], default="both")
    p_ver.add_argument("--json", action="store_true")
    p_ver.set_defaults(func=_cmd_verify)

    p_risk = sub.add_parser("risk", help="Analyze diff risk patterns and automatic tier escalation")
    p_risk.add_argument("ticket")
    p_risk.add_argument("--json", action="store_true")
    p_risk.set_defaults(func=_cmd_risk)

    p_rel = sub.add_parser(
        "related", help="Discover and execute related regression tests (with base comparison)"
    )
    p_rel.add_argument("ticket")
    p_rel.add_argument("--fresh", action="store_true")
    p_rel.add_argument("--json", action="store_true")
    p_rel.set_defaults(func=_cmd_related)

    p_scan = sub.add_parser("scan", help="Scan repo for sibling defect sites matching regex pattern(s)")
    p_scan.add_argument("ticket")
    p_scan.add_argument("--pattern", "-p", action="append", required=True)
    p_scan.add_argument("--subpath", default="")
    p_scan.add_argument("--json", action="store_true")
    p_scan.set_defaults(func=_cmd_scan)

    p_drift = sub.add_parser(
        "drift", help="Check whether default branch drifted over ticket files since base"
    )
    p_drift.add_argument("ticket")
    p_drift.add_argument("--fetch", action="store_true", help="Run `git fetch origin` before checking drift")
    p_drift.add_argument("--json", action="store_true")
    p_drift.set_defaults(func=_cmd_drift)

    p_reb = sub.add_parser(
        "rebase",
        help="Safely rebase ticket worktree onto latest default branch and re-anchor base_sha",
    )
    p_reb.add_argument("ticket")
    p_reb.add_argument("--onto", default="", help="Explicit target ref/SHA (default: origin/<default_branch>)")
    p_reb.add_argument("--no-fetch", action="store_true", help="Skip `git fetch origin` before rebasing")
    p_reb.add_argument("--json", action="store_true")
    p_reb.set_defaults(func=_cmd_rebase)

    p_lease = sub.add_parser(
        "lease",
        help="Issue, list, or revoke runtime-agnostic subagent role leases (for Antigravity/Codex hooks)",
    )
    p_lease.add_argument("ticket")
    p_lease.add_argument("role", nargs="?", default="", help="Subagent role (reviewer, fixer, ...)")
    p_lease.add_argument("--session", default="", help="Bind lease to a specific subagent session/conversation ID")
    p_lease.add_argument("--file", default="", help="Restrict lease to a specific review filename")
    p_lease.add_argument("--ttl", type=int, default=1800, help="Lease TTL in seconds (default: 1800)")
    p_lease.add_argument("--list", action="store_true", help="List active leases")
    p_lease.add_argument("--revoke", default="", help="Revoke a lease ID or 'all'")
    p_lease.add_argument("--json", action="store_true")
    p_lease.set_defaults(func=_cmd_lease)

    p_vt = sub.add_parser(
        "verify-tests",
        help="Deterministic test quality audit: base fast-fail/deadlock, global leaks, and hunk-level mutation",
    )
    p_vt.add_argument("ticket")
    p_vt.add_argument("--preflight", action="store_true", help="Check the base test overlay against the frozen Oracle without issuing a gate receipt")
    p_vt.add_argument("--no-mutation", action="store_true", help="Skip mutation (preview only when mutation is required)")
    p_vt.add_argument("--timeout", type=int, default=0, help="Per-run timeout in seconds")
    p_vt.add_argument("--json", action="store_true")
    p_vt.set_defaults(func=_cmd_verify_tests)

    p_pack = sub.add_parser(
        "pack",
        help="Generate deterministic 2-hop context pack (callers, shared state map, diff stat, checklists)",
    )
    p_pack.add_argument("ticket")
    p_pack.add_argument("--prev-head", default="", help="Previous reviewed SHA for Smart Delta Pack")
    p_pack.add_argument(
        "--blind", action="store_true", help="Omit checklists/fixer notes for blind reviewers"
    )
    p_pack.add_argument("--json", action="store_true")
    p_pack.set_defaults(func=_cmd_pack)

    p_stop = sub.add_parser("stop", help="Stop a ticket with a typed stop reason")
    p_stop.add_argument("ticket")
    p_stop.add_argument("--reason", choices=[r.value for r in StopReason], required=True)
    p_stop.add_argument("--detail", default="")
    p_stop.set_defaults(func=_cmd_stop)

    p_res = sub.add_parser("resume", help="Resume a stopped ticket and ingest verified human reply commands")
    p_res.add_argument("ticket")
    p_res.add_argument("--reply", default="")
    p_res.add_argument("--redo", action="append", choices=[s.value for s in Step])
    p_res.add_argument("--json", action="store_true")
    p_res.set_defaults(func=_cmd_resume)

    p_rev = sub.add_parser("revise", help="Open or escalate an incremental post-publish revision")
    p_rev.add_argument("ticket")
    p_rev.add_argument("--source", choices=[s.value for s in RevisionSource], default="review")
    p_rev.add_argument("--summary", default="")
    p_rev.add_argument("--ref", default="")
    p_rev.add_argument("--track", choices=[t.value for t in RevisionTrack], default="proof")
    p_rev.add_argument("--retest", default="")
    p_rev.add_argument("--no-proof", action="store_true")
    p_rev.add_argument("--no-ai-review", action="store_true")
    p_rev.add_argument("--escalate", default="")
    p_rev.add_argument("--json", action="store_true")
    p_rev.set_defaults(func=_cmd_revise)

    p_waive = sub.add_parser("waive", help="[Human-only] Waive a review finding block with audit trail")
    p_waive.add_argument("ticket")
    p_waive.add_argument("gate")
    p_waive.add_argument("--finding", default="", help="Optional specific finding ID to scope the waiver")
    p_waive.add_argument("--reason", required=True)
    p_waive.add_argument("--author", default="")
    p_waive.add_argument("--comment", default="")
    p_waive.set_defaults(func=_cmd_waive)

    p_acc = sub.add_parser("accept", help="[Human-only] Accept an open point, NV-line, or injected condition")
    p_acc.add_argument("ticket")
    p_acc.add_argument("item")
    p_acc.add_argument("--reason", required=True)
    p_acc.add_argument("--author", default="")
    p_acc.add_argument("--comment", default="")
    p_acc.set_defaults(func=_cmd_accept)

    p_dec = sub.add_parser("decide", help="[Human-only] Decide reachability of an unproven/not_on_page AC")
    p_dec.add_argument("ticket")
    p_dec.add_argument("ac")
    p_dec.add_argument("--limit", choices=["unproven", "not_on_page"], required=True)
    p_dec.add_argument("--reachable", choices=["yes", "no"], required=True)
    p_dec.add_argument("--reason", required=True)
    p_dec.add_argument("--author", default="")
    p_dec.add_argument("--comment", default="")
    p_dec.set_defaults(func=_cmd_decide)

    p_ren = sub.add_parser(
        "render", help="Deterministically render PR body & issue comment with privacy scan"
    )
    p_ren.add_argument("ticket")
    p_ren.add_argument("--json", action="store_true")
    p_ren.set_defaults(func=_cmd_render)

    p_pub = sub.add_parser("publish", help="Push branch, create/update Draft PR, and post verified summary")
    p_pub.add_argument("ticket")
    p_pub.add_argument("--draft-only", action="store_true", help="Request feedback only, requires --partial")
    p_pub.add_argument("--partial", action="store_true", help="Keep the decision STOP and all gates open")
    p_pub.add_argument("--dry-run", action="store_true")
    p_pub.add_argument("--allow-drift", action="store_true", help="Publish even if default branch drifted")
    p_pub.add_argument(
        "--no-auto-merge",
        action="store_true",
        help="Override forge.auto_merge / tracker.close_t0_issue for this publish",
    )
    p_pub.add_argument("--json", action="store_true")
    p_pub.set_defaults(func=_cmd_publish)

    p_har = sub.add_parser("harvest", help="Collect or aggregate reusable facts, shapes, and gaps")
    p_har.add_argument("ticket", nargs="?")
    p_har.add_argument("--all", action="store_true")
    p_har.add_argument(
        "--promote-checklists",
        action="store_true",
        help="Promote harvested defect shapes into compact domain checklists under .fixctl/checklists/",
    )
    p_har.set_defaults(func=_cmd_harvest)

    p_sc = sub.add_parser("scorecard", help="Generate or aggregate objective ticket scorecards")
    p_sc.add_argument("ticket", nargs="?")
    p_sc.add_argument("--all", action="store_true")
    p_sc.add_argument("--json", action="store_true")
    p_sc.add_argument("--last", type=int, help="Most recently opened tickets with --all")
    p_sc.add_argument("--timeline", action="store_true", help="Include observed spans and gate history")
    p_sc.add_argument(
        "--cohorts",
        action="store_true",
        help="Compare completed and unfinished tickets by tier, verifier and cost",
    )
    p_sc.set_defaults(func=_cmd_scorecard)

    p_set = sub.add_parser("setup", help="Install bundled skill pack, subagent roles & guardrail hooks")
    p_set.add_argument("runtime", choices=["claude", "codex", "antigravity", "agy"])
    p_set.add_argument("--scope", choices=["project", "user"], default="project")
    p_set.add_argument("--json", action="store_true")
    p_set.set_defaults(func=_cmd_setup)

    p_doc = sub.add_parser("doctor", help="Check repository, tooling, config, and guardrail readiness")
    p_doc.add_argument("--json", action="store_true")
    p_doc.set_defaults(func=_cmd_doctor)

    p_usage = sub.add_parser("usage", help="Import scoped per-request token counters from JSONL on stdin")
    p_usage.add_argument("ticket")
    p_usage.set_defaults(func=_cmd_usage)

    p_hook = sub.add_parser("hook", help="Execute PreToolUse / SubagentStop / Stop guardrail hook from stdin")
    p_hook.set_defaults(func=_cmd_hook)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except PermissionError as exc:
        print(f"PERMISSION DENIED: {exc}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired as exc:
        print(f"error: command timed out after {exc.timeout}s", file=sys.stderr)
        return 124
    except (ValueError, FileNotFoundError, RuntimeError, NotImplementedError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
