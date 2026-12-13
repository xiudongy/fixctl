"""Atomic file-locked ticket state store (`state.json`)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

from fixctl import __version__
from fixctl.core.models import HEAD_BOUND, ReviewKind, Step, StopReason, Tier, Verdict

SAFE_TICKET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_ticket_id(raw: str) -> str:
    """Accept `#123`, `123`, `GH-123`, `https://github.com/org/repo/issues/123`, or `ENG-42`."""
    text = raw.strip()
    m = re.search(r"/issues/(\d+)(?:[/?#]|$)", text)
    if m:
        return f"GH-{m.group(1)}"
    if text.startswith("#") and text[1:].isdigit():
        return f"GH-{text[1:]}"
    if text.isdigit():
        return f"GH-{text}"
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-")
    if not cleaned or not SAFE_TICKET_RE.match(cleaned):
        raise ValueError(f"Invalid ticket identifier: {raw!r}")
    return cleaned.upper() if re.fullmatch(r"[A-Za-z]+-\d+", cleaned) else cleaned


@dataclass
class GateRecord:
    step: str
    passed: bool
    head: str | None
    at: str
    reasons: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "passed": self.passed,
            "head": self.head,
            "at": self.at,
            "reasons": self.reasons,
            "details": self.details,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> GateRecord:
        return GateRecord(
            step=str(d["step"]),
            passed=bool(d["passed"]),
            head=str(d["head"]) if d.get("head") else None,
            at=str(d.get("at", "")),
            reasons=[str(x) for x in d.get("reasons", [])],
            details=dict(d.get("details", {})),
        )


@dataclass
class ReviewIssue:
    id: str
    kind: str
    round: int
    head: str | None
    file: str
    issued_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "round": self.round,
            "head": self.head,
            "file": self.file,
            "issued_at": self.issued_at,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> ReviewIssue:
        return ReviewIssue(
            id=str(d["id"]),
            kind=str(d["kind"]),
            round=int(d.get("round", 1)),
            head=str(d["head"]) if d.get("head") else None,
            file=str(d["file"]),
            issued_at=str(d.get("issued_at", "")),
        )


@dataclass
class TicketState:
    ticket: str
    title: str = ""
    issue_ref: str = ""
    base_sha: str = ""
    head_sha: str = ""
    branch: str = ""
    worktree: str = ""
    tier: Tier = Tier.T1
    conclusion: Verdict | None = None
    version: str = __version__
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    run: dict[str, Any] | None = None
    stopped: dict[str, Any] | None = None
    gates: list[GateRecord] = field(default_factory=list)
    attempts: dict[str, int] = field(default_factory=dict)
    reviews: list[ReviewIssue] = field(default_factory=list)
    waivers: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    acceptances: list[dict[str, Any]] = field(default_factory=list)
    seals: dict[str, Any] = field(default_factory=lambda: {"files": {}, "heads": []})
    active_revision: dict[str, Any] | None = None
    revisions: list[dict[str, Any]] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)

    def last_gate(self, step: Step | str) -> GateRecord | None:
        name = step.value if isinstance(step, Step) else str(step)
        for rec in reversed(self.gates):
            if rec.step == name:
                return rec
        return None

    def passed_gate(self, step: Step, *, head: str | None = None) -> GateRecord | None:
        rec = self.last_gate(step)
        if rec is None or not rec.passed:
            return None
        if head is not None and rec.head != head:
            return None
        # Keep the original delivery for audit, never spend its receipts on a new revision.
        if (
            step in HEAD_BOUND
            and self.active_revision
            and self.head_sha == rec.head == self.active_revision.get("baseline_head")
        ):
            return None
        if step == Step.FIX and rec.head and self.facts.get("rework_required_from_head") == rec.head:
            return None
        return rec

    def failed_attempts(self, step: Step | str) -> int:
        name = step.value if isinstance(step, Step) else str(step)
        return int(self.attempts.get(name, 0))

    def increment_failure(self, step: Step | str) -> int:
        name = step.value if isinstance(step, Step) else str(step)
        count = int(self.attempts.get(name, 0)) + 1
        self.attempts[name] = count
        return count

    def reset_failure(self, step: Step | str) -> None:
        name = step.value if isinstance(step, Step) else str(step)
        self.attempts[name] = 0

    def review_for(self, kind: ReviewKind, round_num: int, head: str | None) -> ReviewIssue | None:
        for rev in self.reviews:
            if rev.kind == kind.value and rev.round == round_num and rev.head == head:
                return rev
        return None

    def stop(self, reason: StopReason, detail: str = "") -> None:
        self.stopped = {"reason": reason.value, "detail": detail, "at": utc_now()}

    def clear_stop(self) -> None:
        if self.stopped and self.stopped.get("reason") != StopReason.DONE.value:
            self.facts.setdefault("pauses", []).append(
                {"reason": self.stopped.get("reason"), "start": self.stopped.get("at"), "end": utc_now()}
            )
        self.stopped = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "ticket": self.ticket,
            "title": self.title,
            "issue_ref": self.issue_ref,
            "base_sha": self.base_sha,
            "head_sha": self.head_sha,
            "branch": self.branch,
            "worktree": self.worktree,
            "tier": self.tier.value,
            "conclusion": self.conclusion.value if self.conclusion else None,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "run": self.run,
            "stopped": self.stopped,
            "gates": [g.to_dict() for g in self.gates],
            "attempts": self.attempts,
            "reviews": [r.to_dict() for r in self.reviews],
            "waivers": self.waivers,
            "decisions": self.decisions,
            "acceptances": self.acceptances,
            "seals": self.seals,
            "active_revision": self.active_revision,
            "revisions": self.revisions,
            "facts": self.facts,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> TicketState:
        seals = d.get("seals") or {}
        if not isinstance(seals, dict):
            seals = {}
        seals.setdefault("files", {})
        seals.setdefault("heads", [])
        raw_conc = d.get("conclusion")
        return TicketState(
            version=str(d.get("version", __version__)),
            ticket=str(d["ticket"]),
            title=str(d.get("title", "")),
            issue_ref=str(d.get("issue_ref", "")),
            base_sha=str(d.get("base_sha", "")),
            head_sha=str(d.get("head_sha", "")),
            branch=str(d.get("branch", "")),
            worktree=str(d.get("worktree", "")),
            tier=Tier(str(d.get("tier", "T1"))),
            conclusion=Verdict(str(raw_conc)) if raw_conc else None,
            created_at=str(d.get("created_at", utc_now())),
            updated_at=str(d.get("updated_at", utc_now())),
            run=dict(d["run"]) if isinstance(d.get("run"), dict) else None,
            stopped=dict(d["stopped"]) if isinstance(d.get("stopped"), dict) else None,
            gates=[GateRecord.from_dict(g) for g in d.get("gates", []) if isinstance(g, dict)],
            attempts={str(k): int(v) for k, v in (d.get("attempts") or {}).items()},
            reviews=[ReviewIssue.from_dict(r) for r in d.get("reviews", []) if isinstance(r, dict)],
            waivers=[dict(x) for x in d.get("waivers", []) if isinstance(x, dict)],
            decisions=[dict(x) for x in d.get("decisions", []) if isinstance(x, dict)],
            acceptances=[dict(x) for x in d.get("acceptances", []) if isinstance(x, dict)],
            seals=seals,
            active_revision=dict(d["active_revision"])
            if isinstance(d.get("active_revision"), dict)
            else None,
            revisions=[dict(x) for x in d.get("revisions", []) if isinstance(x, dict)],
            facts=dict(d.get("facts", {})) if isinstance(d.get("facts"), dict) else {},
        )


class TicketStore:
    """Manages one ticket directory and atomic file-locked transactions on `state.json`."""

    def __init__(self, ticket: str, root: Path) -> None:
        self.ticket = normalize_ticket_id(ticket)
        self.root = root.resolve()
        self.dir = self.root / self.ticket

    @property
    def state_path(self) -> Path:
        return self.dir / "state.json"

    @property
    def lock_path(self) -> Path:
        return self.dir / ".state.lock"

    def path(self, rel: str) -> Path:
        return self.dir / rel

    def exists(self) -> bool:
        return self.state_path.is_file()

    def ensure_dir(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)

    def read(self) -> TicketState:
        if not self.state_path.is_file():
            raise FileNotFoundError(f"Ticket {self.ticket} not initialized at {self.state_path}")
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        return TicketState.from_dict(raw)

    def write(self, state: TicketState) -> None:
        self.ensure_dir()
        state.updated_at = utc_now()
        state.version = __version__
        payload = json.dumps(state.to_dict(), indent=2, ensure_ascii=False) + "\n"
        fd, tmp = tempfile.mkstemp(dir=str(self.dir), prefix=".state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.state_path)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        self.ensure_dir()
        with open(self.lock_path, "a+", encoding="utf-8") as lock_fh:
            if fcntl is not None:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    @contextlib.contextmanager
    def transaction(self) -> Iterator[TicketState]:
        with self.lock():
            state = self.read() if self.exists() else TicketState(ticket=self.ticket)
            yield state
            self.write(state)

    def read_json(self, rel: str) -> dict[str, Any]:
        p = self.path(rel)
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def write_json(self, rel: str, payload: dict[str, Any]) -> Path:
        p = self.path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, p)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        return p
