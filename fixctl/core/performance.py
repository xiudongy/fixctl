"""Optional ticket-local measurements. Never read host session histories or log command arguments."""

from __future__ import annotations

import contextlib
import json
import re
import time
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any

from fixctl.core.state import TicketState, TicketStore


@contextlib.contextmanager
def measure(store: TicketStore, state: TicketState, name: str) -> Iterator[dict[str, Any]]:
    start = datetime.now(UTC)
    clock = time.monotonic()
    result: dict[str, Any] = {}
    try:
        yield result
    except BaseException:
        result["status"] = "error"
        raise
    finally:
        with contextlib.suppress(OSError, ValueError):
            event = {
                "id": uuid.uuid4().hex,
                "ticket": store.ticket,
                "name": name,
                "base": state.base_sha,
                "head": state.head_sha,
                "revision": (state.active_revision or {}).get("id"),
                "start": start.isoformat(),
                "seconds": round(time.monotonic() - clock, 6),
                "status": result.get("status", "ok"),
            }
            with store.path("timing.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps(event) + "\n")


def _records(store: TicketStore, filename: str) -> Iterator[dict[str, Any]]:
    try:
        with store.path(filename).open("rb") as stream:
            for raw in stream:
                try:
                    r = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(r, dict) or r.get("ticket") != store.ticket:
                    continue
                key = r.get("id")
                if isinstance(key, str) and key:
                    yield r
    except OSError:
        return


ROLES = {"main", "builder", "reproducer", "reviewer", "scanner", "fixer", "harvester"}
STEPS = {"intake", "repro", "diagnose", "scope", "fix", "review", "verify", "evidence", "publish"}


def import_usage(store: TicketStore, lines: Iterable[str]) -> int:
    """Accept only a host's explicit per-request counters. Validate the batch before writing."""
    store.read()
    batch: dict[str, dict[str, Any]] = {}
    allowed = {"ticket", "id", "role", "step", "input", "cached", "output", "cost_microusd"}
    for number, raw in enumerate(lines, 1):
        try:
            row = json.loads(raw)
        except ValueError:
            raise ValueError(f"Invalid usage JSON on line {number}") from None
        if (
            not isinstance(row, dict)
            or set(row) - allowed
            or row.get("ticket") != store.ticket
            or not isinstance(row.get("id"), str)
            or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", row["id"])
            or any(type(row.get(k)) is not int or row[k] < 0 for k in ("input", "cached", "output"))
            or row["cached"] > row["input"]
            or ("cost_microusd" in row and (type(row["cost_microusd"]) is not int or row["cost_microusd"] < 0))
            or ("role" in row and (not isinstance(row["role"], str) or row["role"] not in ROLES))
            or ("step" in row and (not isinstance(row["step"], str) or row["step"] not in STEPS))
        ):
            raise ValueError(f"Invalid or out-of-scope usage on line {number}")
        if batch.setdefault(row["id"], row) != row:
            raise ValueError(f"Conflicting usage ID on line {number}")
    with store.lock():
        for existing in _records(store, "usage.jsonl"):
            if existing["id"] in batch and batch.pop(existing["id"]) != existing:
                raise ValueError("Usage ID already recorded with different values")
        if batch:
            with store.path("usage.jsonl").open("a+b") as stream:
                if stream.tell():
                    stream.seek(-1, 2)
                    if stream.read(1) != b"\n":
                        stream.write(b"\n")
                stream.write(b"".join(json.dumps(row).encode() + b"\n" for row in batch.values()))
    return len(batch)


def token_usage(store: TicketStore) -> dict[str, Any] | None:
    """Host opt-in JSONL. Input includes cached tokens. IDs deduplicate retries of the same export."""
    totals: Counter[str] = Counter()
    roles: Counter[str] = Counter()
    stages: Counter[str] = Counter()
    new_by_role: Counter[str] = Counter()
    new_by_step: Counter[str] = Counter()
    costs: list[int] = []
    seen: set[str] = set()
    for row in _records(store, "usage.jsonl"):
        if row["id"] in seen:
            continue
        values: list[Any] = [row.get(k) for k in ("input", "cached", "output")]
        if not all(type(n) is int and n >= 0 for n in values):
            continue
        inp, cached, out = map(int, values)
        if cached > inp:
            continue
        seen.add(row["id"])
        role = row.get("role")
        if not isinstance(role, str) or role not in ROLES:
            role = "unknown"
        totals.update(
            requests=1,
            input=inp,
            cached=cached,
            output=out,
            uncached_input=inp - cached,
            total=inp + out,
            long_inputs=int(inp > 100000),
        )
        roles[role] += inp + out
        step = row.get("step")
        if not isinstance(step, str) or step not in STEPS:
            step = "unknown"
        stages[step] += inp + out
        new_by_role[role] += inp - cached + out
        new_by_step[step] += inp - cached + out
        cost = row.get("cost_microusd")
        if type(cost) is int and cost >= 0:
            costs.append(cost)
    if not totals:
        return None
    return {
        **totals,
        "uncached_plus_output": totals["uncached_input"] + totals["output"],
        "cache_hit_rate": totals["cached"] / totals["input"] if totals["input"] else None,
        "by_role_uncached_plus_output": dict(new_by_role),
        "by_step_uncached_plus_output": dict(new_by_step),
        "by_role": dict(roles),
        "by_step": dict(stages),
        "cost_microusd": sum(costs) if len(costs) == totals["requests"] else None,
    }


def timings(store: TicketStore, timeline: bool) -> dict[str, Any]:
    """Measure interval union. Do not infer blocking time or agent activity from gaps."""
    spans: list[tuple[float, float, dict[str, Any]]] = []
    seen: set[str] = set()
    for row in _records(store, "timing.jsonl"):
        if row["id"] in seen:
            continue
        duration = row.get("seconds")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not 0 <= duration < 10**9:
            continue
        try:
            start = datetime.fromisoformat(row["start"])
            if not start.tzinfo:
                continue
            ts = start.timestamp()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        seen.add(row["id"])
        spans.append((ts, ts + duration, row))
    spans.sort(key=lambda x: x[0])
    totals: dict[str, float] = {}
    ends: dict[str, float] = {}
    for a, b, event in spans:
        name = event.get("name")
        for key in ("_all", name):
            if isinstance(key, str) and key:
                last = ends.setdefault(key, a)
                totals[key] = totals.get(key, 0.0) + max(0.0, b - max(a, last))
                ends[key] = max(last, b)
    data: dict[str, Any] = {
        "observed_seconds": round(totals.pop("_all", 0), 3) if spans else None,
        "seconds_by_operation": {k: round(v, 3) for k, v in totals.items()},
    }
    if timeline:
        fields = ("name", "id", "revision", "base", "head", "start", "seconds", "status")
        data["timeline"] = [{k: row.get(k) for k in fields} for _, _, row in spans]
    return data
