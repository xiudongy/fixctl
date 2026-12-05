"""Compounding project memory: harvest reusable `facts`, `shapes`, and `gaps` at ticket close."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fixctl.core.state import TicketStore, utc_now

VALID_KINDS = frozenset({"fact", "shape", "gap"})


def validate_harvest(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    candidates = data.get("candidates")
    if not isinstance(candidates, list):
        return ["harvest.json must contain a 'candidates' list"]
    for idx, item in enumerate(candidates):
        if not isinstance(item, dict):
            errors.append(f"candidates[{idx}] must be an object")
            continue
        kind = str(item.get("kind", "")).lower()
        if kind not in VALID_KINDS:
            errors.append(f"candidates[{idx}]: kind must be one of fact, shape, gap (got {kind!r})")
        if not str(item.get("summary", "")).strip():
            errors.append(f"candidates[{idx}]: summary is required")
    return errors


def collect_harvest(store: TicketStore) -> dict[str, Any]:
    """Build or validate `harvest.json` for a ticket, enriching from facts.md and failed gates."""
    existing = store.read_json("harvest.json")
    if existing:
        errors = validate_harvest(existing)
        return {"ticket": store.ticket, "valid": len(errors) == 0, "errors": errors, **existing}

    state = store.read()
    candidates: list[dict[str, Any]] = []

    facts_path = store.path("facts.md")
    if facts_path.is_file():
        for line in facts_path.read_text(encoding="utf-8", errors="replace").splitlines():
            clean = line.strip().lstrip("-* ").strip()
            if clean and not clean.startswith("#"):
                candidates.append({"kind": "fact", "summary": clean[:200], "source": "facts.md"})

    for gate in state.gates:
        if not gate.passed and gate.reasons:
            candidates.append(
                {
                    "kind": "gap",
                    "summary": f"Gate {gate.step} failed: {gate.reasons[0]}"[:200],
                    "source": "state.gates",
                }
            )

    payload = {
        "ticket": store.ticket,
        "collected_at": utc_now(),
        "candidates": candidates,
    }
    store.write_json("harvest.json", payload)
    return {"valid": True, "errors": [], **payload}


def aggregate_harvests(tickets_root: Path) -> dict[str, Any]:
    """Aggregate harvest candidates across every ticket directory."""
    by_kind: dict[str, list[dict[str, Any]]] = {"fact": [], "shape": [], "gap": []}
    tickets_scanned = 0
    if tickets_root.is_dir():
        for tdir in sorted(tickets_root.iterdir()):
            hp = tdir / "harvest.json"
            if not hp.is_file():
                continue
            tickets_scanned += 1
            try:
                data = json.loads(hp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for item in data.get("candidates", []) if isinstance(data, dict) else []:
                if isinstance(item, dict) and item.get("kind") in by_kind:
                    by_kind[str(item["kind"])].append({"ticket": tdir.name, **item})
    return {
        "tickets_scanned": tickets_scanned,
        "counts": {k: len(v) for k, v in by_kind.items()},
        "candidates": by_kind,
    }
