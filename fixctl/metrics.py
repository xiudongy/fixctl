"""Local diagnostics only. Neither the verifier nor publication trusts these records."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

from fixctl import __version__
from fixctl.store import Record, Ticket, read, write


def record(t: Ticket, kind: str, **fields: object) -> None:
    path = t.private / "events.jsonl"
    with suppress(OSError):
        if not path.is_symlink() and (not path.exists() or path.is_file()):
            with path.open("a") as stream:
                stream.write(
                    json.dumps(dict(kind=kind, at=time.time(), version=__version__, **fields)) + "\n"
                )


def rows(path: Path) -> Iterator[Record]:
    if path.is_file() and not path.is_symlink():
        with path.open("rb") as stream:
            for line in stream:
                with suppress(ValueError, RecursionError):
                    row = json.loads(line)
                    if isinstance(row, dict):
                        yield row
                        continue
                yield {}


def usage(t: Ticket) -> Record | None:
    seen: dict[str, tuple] = {}
    skipped = 0
    for row in rows(t.path / "usage.jsonl"):
        key = row.get("id")
        counts: tuple = tuple(row.get(k) for k in ("input", "output", "cached", "cost_microusd"))
        if (
            row.get("ticket") != t.id
            or not isinstance(key, str)
            or not key.strip()
            or any(type(n) is not int or n < 0 for n in counts[:2])
            or any(n is not None and (type(n) is not int or n < 0) for n in counts[2:])
            or (counts[2] or 0) > counts[0]
            or (key in seen and seen[key] != counts)
        ):
            skipped += 1
            continue
        seen[key] = counts
    if not seen and not skipped:
        return None

    def total(index: int):
        values = [v[index] for v in seen.values()]
        return sum(values) if values and None not in values else None

    tokens = sum(v[0] + v[1] for v in seen.values()) if seen else None
    cached = total(2)
    return dict(
        requests=len(seen),
        skipped=skipped,
        total=tokens,
        cached=cached,
        uncached_plus_output=tokens - cached if cached is not None and tokens is not None else None,
        cost_microusd=total(3),
    )


def report(t: Ticket, timeline: bool) -> Record:
    events = list(rows(t.private / "events.jsonl"))
    counts: dict[str, int] = {}
    attempts = []
    start = end = None
    milestones: dict[str, float] = {}
    executed = reused = 0
    errors: dict[str, int] = {}
    for row in events:
        kind = row.get("kind")
        if not isinstance(kind, str) or type(row.get("at")) not in (float, int):
            continue
        counts[kind] = counts.get(kind, 0) + 1
        if kind == "verify" and type(row.get("seconds")) in (float, int):
            attempts.append(row)
            for stage in ("red", "green"):
                if row.get(stage) is True:
                    milestones.setdefault(stage, row["at"])
            if isinstance(row.get("jobs"), list):
                executed += sum(isinstance(j, dict) and "started" in j for j in row["jobs"])
            if isinstance(row.get("plan"), list) and row.get("ok") is True:
                reused += sum(isinstance(c, dict) and c.get("reuse") is True for c in row["plan"])
            error = row.get("error")
            if isinstance(error, str):
                errors[error] = errors.get(error, 0) + 1
        if kind in ("approve", "needs_evidence", "changes_requested"):
            milestones.setdefault("review", row["at"])
            if kind == "approve":
                milestones.setdefault("approved", row["at"])
        if kind == "start" and start is None and type(row.get("opened")) in (float, int):
            start = row["opened"]
        if kind == "published" and end is None:
            end = row["at"]
    result: Record = dict(
        ticket=t.id,
        counts=counts,
        milestones=milestones,
        elapsed_seconds={
            stage: round(at - start, 3)
            for stage, at in milestones.items()
            if start is not None and at >= start
        },
        executed_jobs=executed,
        reused_jobs_on_success=reused,
        verification_errors=errors,
        verification_seconds=round(sum(a["seconds"] for a in attempts), 3) if attempts else None,
        failed_verifications=sum(a.get("ok") is False for a in attempts),
        first_published_at=end,
        usage=usage(t),
        engineering_seconds=round(end - start, 3)
        if start is not None and end is not None and end >= start
        else None,
    )
    if timeline:
        result["timeline"] = events
    return result


def failures(t: Ticket, head: str) -> list[Record]:
    run = t.load("issue")["run"]
    last = {}
    for event in rows(t.private / "events.jsonl"):
        if event.get("kind") == "verify" and event.get("run") == run:
            last = event
    if last.get("head") != head:
        return []
    return [job for job in last.get("jobs", []) if not job.get("ok")]


def active(t: Ticket, **fields: object) -> None:
    """Atomic last-known phase while the exclusive lock is held. Never grants credit."""

    with suppress(OSError):
        write(t.private / "active", dict(at=time.time(), **fields))


def busy(t: Ticket) -> Record:
    result: Record = dict(ticket=t.id, task="wait", next_action=f"fixctl next {t.id} --wait 60")
    with suppress(OSError, ValueError):
        info = read(t.private / "active")
        result["activity"] = {
            k: info[k] for k in ("at", "attempt", "started", "head", "side", "phase", "run") if k in info
        }
    return result
