"""Read paired scorecard exports offline. No lookup or inference of missing measurements."""

import json
import statistics
import sys
from collections import Counter
from pathlib import Path


def endpoint(card: dict) -> str:
    if card.get("first_published_at"):
        return "published"
    if (card.get("draft") or {}).get("current"):
        return "draft"
    return card.get("stopped_reason") or "open"


def compare(pairs: list[dict]) -> dict:
    counts = Counter()
    ratios: dict[str, list[float]] = {}
    seen = set()
    for pair in pairs:
        old, new = pair["base"], pair["candidate"]
        key = old["ticket"]
        if key != new["ticket"] or key in seen:
            raise ValueError("Require exactly one pair per matched ticket")
        seen.add(key)
        before, after = endpoint(old), endpoint(new)
        counts[(before, after)] += 1
        if before != "published" or after != "published":
            continue
        for field in ("engineering_seconds", "total", "uncached_plus_output", "cached", "cost_microusd"):
            a, b = [
                c.get(field) if field == "engineering_seconds" else (c.get("usage") or {}).get(field)
                for c in (old, new)
            ]
            samples = ratios.setdefault(field, [])
            if a is not None and a > 0 and b is not None and b >= 0:
                samples.append(b / a)
    return {
        "endpoints": [dict(base=a, candidate=b, count=n) for (a, b), n in sorted(counts.items())],
        "ratios": {
            name: dict(
                n=len(values),
                P50=statistics.median(values) if values else None,
                P90=statistics.quantiles(values, n=10, method="inclusive")[8] if len(values) > 1 else None,
            )
            for name, values in ratios.items()
        },
    }


if __name__ == "__main__":
    rows = [json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines() if line.strip()]
    print(json.dumps(compare(rows), indent=2))
