"""Short, ticket-local summaries with pointers to the original evidence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig, strip_dot_slash
from fixctl.core.decision import Decision, decide, observe
from fixctl.core.gates import scope_plan_files
from fixctl.core.git_ops import changed_files
from fixctl.core.label import LabelReport, compute_label
from fixctl.core.state import TicketState, TicketStore


def find_active_ticket_overlaps(
    tickets_root: Path,
    current_ticket: str,
    watched_files: list[str],
) -> list[dict[str, Any]]:
    """Detect other active (non-published, non-stopped) tickets touching the same files."""
    watched = {strip_dot_slash(f) for f in watched_files if f}
    if not watched or not tickets_root.is_dir():
        return []
    overlaps: list[dict[str, Any]] = []
    for tdir in sorted(tickets_root.iterdir()):
        if not tdir.is_dir() or tdir.name == current_ticket:
            continue
        if not (tdir / "state.json").is_file():
            continue
        other_store = TicketStore(tdir.name, tickets_root)
        try:
            other_state = other_store.read()
        except (OSError, ValueError, KeyError):
            continue
        if other_state.stopped or any(g.step == "publish" and g.passed for g in other_state.gates):
            continue
        other_files: set[str] = set(scope_plan_files(other_store.read_json("scope.json")))
        other_wt = Path(other_state.worktree) if other_state.worktree else None
        if (
            other_wt
            and other_wt.is_dir()
            and other_state.base_sha
            and other_state.head_sha
            and other_state.head_sha != other_state.base_sha
        ):
            other_files.update(
                strip_dot_slash(f)
                for f in changed_files(other_wt, other_state.base_sha, other_state.head_sha)
            )
        shared = sorted(watched & other_files)
        if shared:
            overlaps.append({"ticket": other_state.ticket or tdir.name, "files": shared})
    return overlaps


def _finding_summary_text(f: dict[str, Any]) -> str:
    return str(f.get("title") or f.get("summary") or "").strip()


def build_ticket_summary(
    store: TicketStore, state: TicketState, cfg: FixctlConfig, *, decision: Decision | None = None
) -> dict[str, Any]:
    """Build a compact orchestrator digest (verdicts, finding IDs/severities, counts) without full prose."""
    decision = decision or decide(observe(store, state, cfg))
    review_summaries: list[dict[str, Any]] = []
    for rev in state.reviews:
        rdata = store.read_json(rev.file)
        if not rdata:
            review_summaries.append({"id": rev.id, "kind": rev.kind, "round": rev.round, "status": "pending"})
            continue
        findings = [
            {
                "id": str(f.get("id", "")),
                "severity": str(f.get("severity", "")),
                "file": str(f.get("file") or f.get("location") or ""),
                "title": _finding_summary_text(f)[:100],
            }
            for f in (rdata.get("findings") or [])
            if isinstance(f, dict) and str(f.get("severity", "")).lower() != "note"
        ]
        review_summaries.append(
            {
                "id": rev.id,
                "kind": rev.kind,
                "round": rev.round,
                "verdict": str(rdata.get("verdict", "")),
                "actionable_count": len(findings),
                "findings": findings,
            }
        )

    watched: list[str] = []
    wt = Path(state.worktree) if state.worktree and Path(state.worktree).is_dir() else None
    if wt and state.base_sha and state.head_sha and state.head_sha != state.base_sha:
        watched = changed_files(wt, state.base_sha, state.head_sha)
    else:
        watched = scope_plan_files(store.read_json("scope.json"))
    overlaps = find_active_ticket_overlaps(cfg.tickets_root, state.ticket, watched)

    tq = store.read_json("test-quality.json")
    tq_short = (
        {
            "passed": tq.get("passed"),
            "hunk_killed": (tq.get("mutation") or {}).get("killed", 0),
            "hunk_total": (tq.get("mutation") or {}).get("total_hunks", 0),
            "micro_survived": len((tq.get("micro_mutation") or {}).get("survived", [])),
        }
        if tq
        else None
    )
    scope_bytes = len(store.path("scope.json").read_bytes()) if store.path("scope.json").is_file() else 0

    return {
        "ticket": state.ticket,
        "title": state.title,
        "review_reasons": state.review_reasons,
        "base_sha": state.base_sha[:12],
        "head_sha": state.head_sha[:12] if state.head_sha else "",
        "stopped": state.stopped,
        **decision.summary(),
        "scope_bytes": scope_bytes,
        "scope_limit_bytes": cfg.governance.scope_max_bytes,
        "reviews": review_summaries,
        "test_quality": tq_short,
        "active_ticket_overlaps": overlaps,
    }


def facts_entry(store: TicketStore, cfg: FixctlConfig) -> str:
    """Bound the initial read, keeping the authoritative facts and their line numbers intact."""
    source = store.path("facts.md")
    if not source.is_file():
        return "facts.md"
    content = source.read_bytes()
    lines = content.decode(errors="replace").splitlines()
    if len(content) <= cfg.governance.facts_max_bytes and len(lines) <= cfg.governance.facts_max_lines:
        return "facts.md"
    index = store.path("facts-index.md")
    preview = [f"Excerpt of facts.md ({len(lines)} lines). Read original ranges as needed."]
    for n, line in enumerate(lines, 1):
        if line.strip():
            preview.append(f"L{n} {line[:120]}")
        if len(preview) >= 15:
            break
    try:
        index.write_text("\n".join(preview) + "\n", encoding="utf-8")
    except OSError:
        return "facts.md"
    return index.name


def proof_summary(
    store: TicketStore, *, ac: str | None, failed: bool, report: LabelReport | None = None
) -> list[dict[str, Any]]:
    """Expose short per-AC observations. A defect failing on base is expected."""

    record = store.read_json("verify.json")
    logs = [side["log"] for side in (record.get("base"), record.get("fix")) if side and side.get("log")]
    return [
        dict(
            ac=r.ac.id,
            kind=r.ac.kind,
            scenario=r.ac.scenario,
            base=r.base_status,
            fix=r.fix_status,
            met=r.met,
            gaps=list(r.gaps),
            detail="; ".join(r.gaps) or r.note[:180],
            logs=logs,
        )
        for r in (report or compute_label(store, store.read())).ac_rows
        if (not ac or ac == r.ac.id) and (not failed or not r.met)
    ]


def current_failures(store: TicketStore, state: TicketState) -> list[str]:
    """Collate same-head CI and local failures without waiting for new results."""
    notes = []
    ci = store.read_json("ci.json")
    if ci.get("head_sha") == state.head_sha and ci.get("status") == "fail":
        names = [
            str(check.get("name", ""))[:100]
            for check in ci.get("checks", [])
            if isinstance(check, dict)
            and check.get("conclusion") in ("failure", "error", "timed_out", "cancelled")
        ]
        notes.append("CI failed (ci.json): " + ", ".join(names[:12]))
    for filename in ("related.json", "test-quality.json"):
        data = store.read_json(filename)
        if data.get("head_sha") == state.head_sha and data.get("passed") is False:
            notes.append(f"Check failed. Inspect {filename}.")
    return notes
