"""Read local events and optional host usage without opening the ticket or running project code."""

import argparse
import json
from pathlib import Path

from fixctl.events import rows
from fixctl.store import Record, Ticket, number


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
    for row in events:
        kind = row.get("kind")
        if not isinstance(kind, str) or type(row.get("at")) not in (float, int):
            continue
        counts[kind] = counts.get(kind, 0) + 1
        if kind == "verify" and type(row.get("seconds")) in (float, int):
            attempts.append(row)
        if kind == "start" and start is None and type(row.get("opened")) in (float, int):
            start = row["opened"]
        if kind == "published" and end is None:
            end = row["at"]
    result: Record = dict(
        ticket=t.id,
        counts=counts,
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issue", type=number)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--timeline", action="store_true")
    args = parser.parse_args()
    ticket = Ticket(args.repo.resolve(), args.issue)
    try:
        if not (ticket.private / "events.jsonl").is_file():
            parser.error("No local event history for this ticket")
        print(json.dumps(report(ticket, args.timeline), ensure_ascii=False))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
