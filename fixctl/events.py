"""Local diagnostics only. Neither the verifier nor publication trusts these records."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

from fixctl.store import Record, Ticket


def record(t: Ticket, kind: str, **fields: object) -> None:
    path = t.private / "events.jsonl"
    with suppress(OSError):
        if not path.is_symlink() and (not path.exists() or path.is_file()):
            with path.open("a") as stream:
                stream.write(json.dumps(dict(kind=kind, at=time.time(), **fields)) + "\n")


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
    return [job for job in last.get("jobs", []) if not job.get("ok")]
