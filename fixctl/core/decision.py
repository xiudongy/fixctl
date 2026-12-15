"""One read-only view of the ticket. No work is dispatched here."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from fixctl.core.acceptance import counterexamples
from fixctl.core.config import FixctlConfig
from fixctl.core.evidence import evidence_digest, proof_error, stale_reviews
from fixctl.core.git_ops import current_head
from fixctl.core.models import HEAD_BOUND, Step, Verdict
from fixctl.core.seals import sha256_file
from fixctl.core.state import TicketState, TicketStore


def steps_for_state(state: TicketState, cfg: FixctlConfig | None = None) -> tuple[Step, ...]:
    if state.conclusion in (Verdict.DUPLICATE, Verdict.WONTFIX):
        return Step.INTAKE, Step.PUBLISH
    if state.conclusion is not None:
        return Step.INTAKE, Step.REPRO, Step.REVIEW, Step.PUBLISH
    checks = (Step.VERIFY, Step.REVIEW)
    if cfg and not cfg.verifier.verify_first:
        checks = checks[::-1]
    return Step.INTAKE, Step.REPRO, Step.DIAGNOSE, Step.SCOPE, Step.FIX, *checks, Step.EVIDENCE, Step.PUBLISH


@dataclass(frozen=True)
class Snapshot:
    steps: tuple[Step, ...]
    passed: frozenset[Step]
    stop: str = ""
    proof_error: str = ""
    diagnosis_wrong: bool = False
    checks_changed: bool = False
    changed_reviews: tuple[Step, ...] = ()
    conflict: str = ""


@dataclass(frozen=True)
class Decision:
    steps: tuple[Step, ...]
    passed: tuple[Step, ...]
    invalid: frozenset[Step]
    next_step: Step | None
    blocker: str

    def missing(self, target: Step) -> list[str]:
        if target not in self.steps:
            return [f"step `{target.value}` is not part of active pipeline {[s.value for s in self.steps]}"]
        return [s.value for s in self.steps[: self.steps.index(target)] if s not in self.passed]

    def prerequisite_error(self, target: Step) -> str:
        if target == Step.PUBLISH and self.blocker:
            return self.blocker
        if missing := self.missing(target):
            return f"cannot pass {target.value} out of order; prerequisite step(s) not passed: {', '.join(missing)}"
        return ""

    def summary(self) -> dict:
        return {
            "next_step": self.next_step,
            "passed_steps": list(self.passed),
            "ready_to_publish": self.next_step == Step.PUBLISH,
            "blocker": self.blocker,
        }


def decide(facts: Snapshot) -> Decision:
    """No I/O, dispatch, leases, gate writes or automatic retries."""
    invalid = set(facts.changed_reviews)
    if facts.proof_error:
        invalid.add(Step.VERIFY)
    if facts.diagnosis_wrong:
        invalid.update((Step.DIAGNOSE, Step.SCOPE, *HEAD_BOUND))
    elif facts.checks_changed:
        invalid.add(Step.FIX)
    if invalid:
        invalid.update((Step.EVIDENCE, Step.PUBLISH))
    if facts.conflict:
        invalid.update((Step.REVIEW, Step.EVIDENCE, Step.PUBLISH))
    passed = tuple(s for s in facts.steps if s in facts.passed and s not in invalid)
    pending = next((s for s in facts.steps if s not in passed), None)
    blocker = facts.stop or facts.proof_error or facts.conflict
    if not blocker and facts.diagnosis_wrong:
        blocker = "diagnosis challenged"
    if not blocker and facts.checks_changed:
        blocker = "local check receipts changed"
    if not blocker and facts.changed_reviews:
        blocker = "review artifact changed"
    if not blocker and pending and pending != Step.PUBLISH:
        blocker = f"prerequisite gate(s) not passed: {pending.value}"
    return Decision(facts.steps, passed, frozenset(invalid), None if facts.stop else pending, blocker)


def recorded(state: TicketState, cfg: FixctlConfig | None = None) -> Snapshot:
    steps = steps_for_state(state, cfg)
    head = None if state.conclusion else state.head_sha
    passed = frozenset(s for s in steps if state.passed_gate(s, head=head if s in HEAD_BOUND else None))
    if not state.conclusion and (not head or head == state.base_sha):
        passed = passed.difference(HEAD_BOUND)
    return Snapshot(steps, passed, (state.stopped or {}).get("reason", ""))


def observe(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> Snapshot:
    """Inspect only receipts that could be spent on this head. Never mutate a ticket on read."""
    facts = recorded(state, cfg)
    if state.conclusion:
        return facts
    if store.path("diagnosis-wrong.json").is_file() and not state.facts.get("diagnosis_wrong_handled"):
        return replace(facts, diagnosis_wrong=True)
    fix = state.passed_gate(Step.FIX, head=state.head_sha)
    if fix and any(
        not store.path(name).is_file() or sha256_file(store.path(name)) != expected
        for name, expected in fix.details.get("check_hashes", {}).items()
    ):
        facts = replace(facts, checks_changed=True)
    error = ""
    verified = state.passed_gate(Step.VERIFY, head=state.head_sha)
    if verified:
        if not state.worktree or not Path(state.worktree).is_dir():
            error = "verified worktree unavailable"
        elif verified.details.get("evidence_digest") != evidence_digest(store):
            error = "verification record changed"
        else:
            error = proof_error(store, state, cfg)
    changed = tuple(
        s for s in (Step.REVIEW, Step.EVIDENCE) if s in facts.passed and stale_reviews(store, state, cfg, s)
    )
    conflicts = counterexamples(store, state) if Step.REVIEW in facts.passed else ()
    return replace(
        facts,
        proof_error=error,
        changed_reviews=changed,
        conflict=f"unresolved counterexamples for {', '.join(conflicts)}" if conflicts else "",
    )


def live_state(store: TicketStore) -> TicketState:
    state = store.read()
    if not state.stopped:
        sync_head(state)
    return state


def sync_head(state: TicketState) -> None:
    if state.worktree and Path(state.worktree).is_dir() and (head := current_head(Path(state.worktree))):
        state.head_sha = head


def missing_prerequisites(state: TicketState, target: Step, cfg: FixctlConfig | None = None) -> list[str]:
    return decide(recorded(state, cfg)).missing(target)
