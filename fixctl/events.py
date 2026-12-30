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


def failures(t: Ticket, head: str) -> list[Record]:
    run = t.load("issue")["run"]
    last = {}
    for event in rows(t.private / "events.jsonl"):
        if event.get("kind") == "verify" and event.get("run") == run:
            last = event
    if last.get("head") != head:
        return []
    failed = [job for job in last.get("jobs", []) if not job.get("ok")]
    if not failed and last.get("error"):
        return [dict(phase=last.get("phase", "inputs"), error=last["error"])]
    return failed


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
