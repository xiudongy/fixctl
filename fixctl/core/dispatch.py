"""Issue work only after a decision, while the ticket lock is held."""

from __future__ import annotations

import difflib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig
from fixctl.core.context_pack import (
    build_context_pack,
    build_rework_pack,
    build_shard_context_pack,
    current_failures,
    facts_entry,
)
from fixctl.core.evidence import evidence_digest
from fixctl.core.gates import current_plan, plan_review_required, required_review_kinds, scope_shards
from fixctl.core.models import STEP_ACTORS, NextInstruction, ReviewKind, Step, StopReason
from fixctl.core.seals import sha256_file
from fixctl.core.state import ReviewIssue, TicketState, TicketStore, utc_now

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


def _write_plan_delta(store: TicketStore, cur_round: int, prev_review: ReviewIssue | None) -> str:
    """Write a compact delta pack for plan review round 2+ (`scope.json` diff + open findings only)."""
    cur_text = store.path("scope.json").read_text(encoding="utf-8", errors="replace").splitlines()
    prev_snap = store.path(f"scope-P{cur_round - 1}.json")
    prev_text = (
        prev_snap.read_text(encoding="utf-8", errors="replace").splitlines() if prev_snap.is_file() else []
    )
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
    if (
        existing
        and existing[-1].round > state.facts.get("superseded_plan_round", 0)
        and current_plan(store, existing[-1].round)
    ):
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
    head = None if state.conclusion is not None else state.head_sha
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


@dataclass
class Dispatch:
    store: TicketStore
    state: TicketState
    cfg: FixctlConfig

    def task(
        self,
        step: Step,
        brief: str,
        *,
        actor: str = "",
        action: str = "",
        file: str = "",
        review_id: str = "",
        tasks: tuple[dict[str, Any], ...] = (),
        fresh: bool = False,
    ) -> NextInstruction:
        actor = actor or STEP_ACTORS[step]
        return NextInstruction(
            kind="STEP",
            step=step,
            actor=actor,
            action=action,
            review_id=review_id,
            agent_line=self.cfg.models.for_role(actor),
            step_file=f"steps/{step.value}.md",
            session="fresh" if fresh or actor == "reviewer" else "",
            parallel_tasks=tasks,
            result_file=str(self.store.path(file or RESULT_FILES[step])),
            brief=brief,
        )

    @property
    def location(self) -> str:
        s = self.state
        return f"ticket {s.ticket}; ticket dir {self.store.dir}; worktree {s.worktree}; base {s.base_sha}; head {s.head_sha}; "

    def issue(self, step: Step) -> NextInstruction:
        store, state = self.store, self.state
        if step == Step.REVIEW:
            return self.review()
        if step == Step.EVIDENCE:
            return self.audit()
        if step in (Step.VERIFY, Step.PUBLISH):
            return self.task(step, f"Run `fixctl {step.value} {state.ticket}`.")
        if step == Step.REPRO:
            brief = self.location + "Read preflight.json and attachments. "
            if state.conclusion:
                return self.task(
                    step,
                    brief + "Verify the non-code conclusion independently. Write conclusion.json.",
                    file="conclusion.json",
                )
            return self.task(
                step,
                brief
                + f"Derive ACs independently. Write ac.json, repro/run.sh and facts.md. Run fixctl verify {state.ticket} --side base. After RED trace on base per steps/diagnose.md and steps/scope.md. Return diagnosis.json and scope.json to main for done investigate. No production edits.",
                action="investigate",
            )
        if step == Step.FIX:
            return self.fix()
        if (
            step == Step.SCOPE
            and store.path("scope.json").is_file()
            and plan_review_required(self.cfg, state, store)
        ):
            return self.plan()
        brief = self.location + f"read {facts_entry(store, self.cfg)}; write {store.path(RESULT_FILES[step])}"
        if step == Step.DIAGNOSE:
            brief += f". Trace on locked base. Run fixctl done {state.ticket} diagnose. Stop on a decision, otherwise prepare scope.json. No production edits."
        elif step == Step.SCOPE:
            brief += self.navigation("scope") + "; return the plan to main before coding"
        return self.task(step, brief, action="resume_investigation" if step != Step.INTAKE else "")

    def navigation(self, name: str, *, blind: bool = False, previous: str = "") -> str:
        if self.state.conclusion or not self.state.worktree or not Path(self.state.worktree).is_dir():
            return ""
        try:
            pack = build_context_pack(
                self.store,
                self.state,
                self.cfg,
                prev_head=previous,
                out_md=f"context-pack-{name}.md",
                include_blind_safe_only=blind,
            )
            return f"; mode {pack.get('delta_mode', 'full')}; read {pack['markdown_file']}"
        except (OSError, ValueError, RuntimeError, KeyError):
            return "; navigation unavailable, inspect original sources"

    def fix(self) -> NextInstruction:
        store, state, cfg = self.store, self.state, self.cfg
        if state.facts.get("rework_required_from_head"):
            failures = state.facts.get("verify_failed_reasons")
            if failures:
                reason = "pre-review verify failure" if cfg.verifier.verify_first else "proof failure"
                notes = "; ".join(map(str, failures[:4] + current_failures(store, state)))[:600]
                brief = f"{reason}: {notes}. Inspect verify.json and fixctl summary {state.ticket} --failed."
            else:
                last = max((r.round for r in state.reviews if r.kind != "plan"), default=1)
                try:
                    pack = build_rework_pack(store, state, cfg, round_num=last)
                    brief = f"Read {pack}. Fix only open findings."
                except (OSError, ValueError, RuntimeError, KeyError):
                    brief = f"Inspect review round {last}."
            return self.task(Step.FIX, self.location + brief, action="rework_fix", fresh=True)
        shards = scope_shards(store.read_json("scope.json")) if cfg.governance.parallel_fix_shards else []
        if len(shards) < 2:
            return self.task(
                Step.FIX,
                self.location + f"read {facts_entry(store, cfg)} and scope.json" + self.navigation("fix"),
            )
        tasks = []
        for shard in shards:
            sid, files = shard["id"], shard["files"]
            pack = build_shard_context_pack(store, state, cfg, shard, shards)
            tasks.append(
                dict(
                    id=f"fix-{sid}",
                    shard_id=sid,
                    files=files,
                    actor="fixer",
                    session="fresh",
                    result_file=str(store.path(RESULT_FILES[Step.FIX])),
                    agent_line=cfg.models.fixer,
                    brief=self.location
                    + f"shard {sid}; read {pack}; edit ONLY {', '.join(files)}. Leave commit to the coordinating fixer.",
                )
            )
        return self.task(
            Step.FIX,
            self.location + "Coordinate disjoint shards, then commit and check the combined change as fixer.",
            action="parallel_fix",
            fresh=True,
            tasks=tuple(tasks),
        )

    def plan(self) -> NextInstruction:
        store, state = self.store, self.state
        completed = [
            r
            for r in state.reviews
            if r.kind == "plan"
            and r.round > state.facts.get("superseded_plan_round", 0)
            and store.path(r.file).is_file()
        ]
        limit = self.cfg.governance.max_plan_rechecks
        if (
            completed
            and len(completed) >= limit
            and store.read_json(completed[-1].file).get("verdict") != "approve"
        ):
            return self.stop(StopReason.PLAN_REVIEW_LIMIT, f"Plan review limit ({limit}) reached.")
        scope = store.path("scope.json")
        digest = sha256_file(scope)
        for key, reason in (
            ("scope_drift_digest", "refresh citations against new base_sha"),
            ("plan_rejected_digest", "address open plan review findings"),
        ):
            if state.facts.get(key) == digest:
                return self.task(
                    Step.SCOPE, self.location + f"update {scope} to {reason}", action="correct_plan"
                )
        issue = _ensure_plan_review_issue(store, state)
        snap = store.path(f"scope-P{issue.round}.json")
        if not snap.is_file():
            snap.write_bytes(scope.read_bytes())
        note = "independently review scope.json against diagnosis.json"
        if completed and issue.round > completed[-1].round:
            note = f"read plan delta {_write_plan_delta(store, issue.round, completed[-1])} and check open findings"
        return self.task(
            Step.SCOPE,
            self.location
            + f"review {issue.id}; {note}; do not read facts.md; write {store.path(issue.file)}",
            action="review_plan",
            actor="reviewer",
            review_id=issue.id,
            file=issue.file,
        )

    def stop(self, reason: StopReason, detail: str) -> NextInstruction:
        self.state.stop(reason, detail)
        return NextInstruction(kind="STOP", stop_reason=reason, detail=detail)

    def review(self) -> NextInstruction:
        store, state, cfg = self.store, self.state, self.cfg
        prior = [
            r for r in state.reviews if r.kind != "plan" and r.round > state.facts.get("superseded_round", 0)
        ]
        limit = cfg.governance.max_review_rounds
        if len({r.round for r in prior}) > limit:
            return self.stop(StopReason.GATE_STUCK, f"Review round limit ({limit}) exceeded.")
        issues = _ensure_code_review_issues(store, state, cfg)
        pending = [r for r in issues if not store.path(r.file).is_file()]
        rnd = issues[0].round
        if not pending:
            file = f"dispositions-{rnd}.json"
            return self.task(
                Step.REVIEW,
                self.location + f"read {[r.file for r in issues]}; write {store.path(file)}",
                actor="main",
                action="record_dispositions",
                file=file,
            )
        previous = next((r.head for r in reversed(prior) if r.head and r.head != state.head_sha), "")
        note = self.navigation(f"R{rnd}", blind=True, previous=previous)

        def brief(r: ReviewIssue) -> str:
            audit = ""
            if not state.conclusion and cfg.verifier.verify_first and r.kind in ("combined", "tests"):
                audit = f"; audit both sides and raw logs in verify.json. Include evidence_digest={evidence_digest(store)} only if independently confirmed"
            return (
                self.location
                + f"review {r.id} ({r.kind}){note}{audit}; do not read fixer reasoning or facts.md; write {store.path(r.file)}"
            )

        tasks = ()
        if cfg.governance.parallel_reviews and len(pending) > 1:
            tasks = tuple(
                dict(
                    review_id=r.id,
                    kind=r.kind,
                    actor="reviewer",
                    session="fresh",
                    result_file=str(store.path(r.file)),
                    brief=brief(r),
                    agent_line=cfg.models.reviewer,
                )
                for r in pending
            )
        first = pending[0]
        return self.task(
            Step.REVIEW, brief(first), action="review_code", review_id=first.id, file=first.file, tasks=tasks
        )

    def audit(self) -> NextInstruction:
        state, digest = self.state, evidence_digest(self.store)
        issued = state.facts.get("issued_evidence", {})
        if issued.get("digest") != digest or issued.get("head") != state.head_sha:
            rid = f"E-{uuid.uuid4().hex}"
            issued = dict(file=f"review-{rid}.json", head=state.head_sha, digest=digest, id=rid)
            state.facts["issued_evidence"] = issued
        rid, file = issued["id"], issued["file"]
        return self.task(
            Step.EVIDENCE,
            self.location
            + f"Independently audit preflight.json, ac.json, scripts and both logs in verify.json. Check RED and each guard. Set evidence_digest={digest} and review_id={rid}; write {self.store.path(file)}",
            action="review_evidence",
            review_id=rid,
            file=file,
        )
