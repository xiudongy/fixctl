"""Core domain enums and dataclasses for fixctl."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Tier(StrEnum):
    T0 = "T0"
    T1 = "T1"
    T2 = "T2"
    T3 = "T3"


TIER_RANK: dict[Tier, int] = {Tier.T0: 0, Tier.T1: 1, Tier.T2: 2, Tier.T3: 3}


class Step(StrEnum):
    INTAKE = "intake"
    REPRO = "repro"
    DIAGNOSE = "diagnose"
    SCOPE = "scope"
    FIX = "fix"
    REVIEW = "review"
    VERIFY = "verify"
    EVIDENCE = "evidence"
    PUBLISH = "publish"


HEAD_BOUND: frozenset[Step] = frozenset({Step.FIX, Step.REVIEW, Step.VERIFY, Step.EVIDENCE, Step.PUBLISH})

STEP_ACTORS: dict[Step, str] = {
    Step.INTAKE: "main",
    Step.REPRO: "reproducer",
    Step.DIAGNOSE: "builder",
    Step.SCOPE: "builder",
    Step.FIX: "fixer",
    Step.REVIEW: "reviewer",
    Step.VERIFY: "script",
    Step.EVIDENCE: "reviewer",
    Step.PUBLISH: "main",
}


class Verdict(StrEnum):
    BY_DESIGN = "by_design"
    CONFIG_OR_DATA = "config_or_data"
    FIXED_ON_MAIN = "fixed_on_main"
    DUPLICATE = "duplicate"
    WONTFIX = "wontfix"


class StopReason(StrEnum):
    DONE = "done"
    PRODUCT_QUESTION = "product_question"
    ARCHITECTURE_CHOICE = "architecture_choice"
    STALE_BASE = "stale_base"
    NO_ACCESS = "no_access"
    NOT_REPRODUCED = "not_reproduced"
    SECOND_FIX_FAILED = "second_fix_failed"
    GATE_STUCK = "gate_stuck"
    PLAN_REVIEW_LIMIT = "plan_review_limit"
    VERIFIER_BROKEN = "verifier_broken"
    BLOCKED = "blocked"


class ReviewKind(StrEnum):
    PLAN = "plan"
    ATTACK = "attack"
    TESTS = "tests"
    COMBINED = "combined"
    CONCLUSION = "conclusion"
    RECHECK = "recheck"


class RevisionTrack(StrEnum):
    LITE = "lite"
    UNIT = "unit"
    PROOF = "proof"
    FULL = "full"


TRACK_RANK: dict[RevisionTrack, int] = {
    RevisionTrack.LITE: 0,
    RevisionTrack.UNIT: 1,
    RevisionTrack.PROOF: 2,
    RevisionTrack.FULL: 3,
}


class RevisionSource(StrEnum):
    REVIEW = "review"
    CI = "ci"
    QA = "qa"


@dataclass(frozen=True)
class GateOutcome:
    passed: bool
    reasons: tuple[str, ...] = ()
    next_action: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "reasons": list(self.reasons),
            "next_action": self.next_action,
            "details": self.details,
        }


@dataclass(frozen=True)
class NextInstruction:
    kind: str  # "STEP" | "STOP" | "ERROR"
    step: Step | None = None
    actor: str = ""
    tier: Tier = Tier.T1
    step_file: str = ""
    result_file: str = ""
    brief: str = ""
    agent_line: str = ""
    stop_reason: StopReason | None = None
    detail: str = ""
    review_id: str = ""
    action: str = ""
    session: str = ""  # "" | "fresh" (instructs orchestrator to spawn a fresh short-context worker)
    parallel_tasks: tuple[dict[str, Any], ...] = ()

    @property
    def phase(self) -> str | None:
        if self.step in (Step.INTAKE, Step.REPRO, Step.DIAGNOSE, Step.SCOPE):
            return "investigate"
        if self.step in (Step.VERIFY, Step.EVIDENCE):
            return "proof"
        return self.step.value if self.step else None

    def format_text(self) -> str:
        if self.kind == "ERROR":
            return f"ERROR: {self.detail}\n"
        if self.kind == "STOP":
            lines = [
                f"STOP: {self.stop_reason.value if self.stop_reason else 'blocked'}",
                f"TIER: {self.tier.value}",
            ]
            if self.detail:
                lines.append(f"DETAIL: {self.detail}")
            if self.brief:
                lines.append("BRIEF:")
                lines.append(self.brief)
            return "\n".join(lines) + "\n"
        lines = [
            f"STEP: {self.step.value if self.step else ''}",
            f"PHASE: {self.phase}",
            f"ACTOR: {self.actor}",
            f"TIER: {self.tier.value}",
        ]
        if self.action:
            lines.append(f"ACTION: {self.action}")
        if self.session:
            lines.append(f"SESSION: {self.session}")
        if self.review_id:
            lines.append(f"REVIEW ID: {self.review_id}")
        if self.step_file:
            lines.append(f"STEP FILE: {self.step_file}")
        if self.result_file:
            lines.append(f"RESULT FILE: {self.result_file}")
        if self.brief:
            lines.append("BRIEF:")
            lines.append(self.brief)
        if self.agent_line:
            lines.append(f"AGENT: {self.agent_line}")
        if len(self.parallel_tasks) > 1:
            lines.append(f"PARALLEL TASKS ({len(self.parallel_tasks)}):")
            for idx, task in enumerate(self.parallel_tasks, 1):
                rid = task.get("review_id") or task.get("id") or f"task-{idx}"
                sess = f" | SESSION={task['session']}" if task.get("session") else ""
                lines.append(
                    f"  [{idx}] {rid} | ACTOR={task.get('actor', '')} | RESULT={task.get('result_file', '')} | AGENT={task.get('agent_line', '')}{sess}"
                )
                lines.append(f"      BRIEF: {task.get('brief', '')}")
        return "\n".join(lines) + "\n"
