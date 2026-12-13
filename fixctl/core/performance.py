"""Optional ticket-local measurements. Never read host session histories or log command arguments."""

from __future__ import annotations

import contextlib
import json
import time
import uuid
from collections import Counter
from collections.abc import Iterator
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


def token_usage(store: TicketStore) -> dict[str, Any] | None:
    """Host opt-in JSONL. Input includes cached tokens. IDs deduplicate retries of the same export."""
    totals: Counter[str] = Counter()
    roles: Counter[str] = Counter()
    stages: Counter[str] = Counter()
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
        if role not in (
            "main",
            "builder",
            "reproducer",
            "reviewer",
            "scanner",
            "diagnoser",
            "fixer",
            "harvester",
        ):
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
        stages[
            step
            if step
            in ("intake", "repro", "diagnose", "scope", "fix", "review", "verify", "evidence", "publish")
            else "unknown"
        ] += inp + out
        cost = row.get("cost_microusd")
        if type(cost) is int and cost >= 0:
            costs.append(cost)
    if not totals:
        return None
    return {
        **totals,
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
