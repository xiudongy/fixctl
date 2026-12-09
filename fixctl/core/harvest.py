"""Compounding project memory: harvest reusable `facts`, `shapes`, and `gaps` at ticket close."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fixctl.core.privacy import scan_privacy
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

    # Extract high-signal review findings as reusable defect-pattern shapes
    seen_patterns: set[str] = set()
    for rev in state.reviews:
        rdata = store.read_json(rev.file)
        for f in rdata.get("findings", []) if isinstance(rdata.get("findings"), list) else []:
            if not isinstance(f, dict):
                continue
            sev = str(f.get("severity", "")).lower()
            if sev not in ("critical", "high", "medium"):
                continue
            fpath = str(f.get("file") or f.get("location") or "").split(":", 1)[0].strip()
            title = str(f.get("title") or f.get("summary") or "").strip()
            if not title:
                continue
            summary = f"[{fpath}] {title}" if fpath else title
            if scan_privacy(summary):
                continue
            if summary in seen_patterns:
                continue
            seen_patterns.add(summary)
            candidates.append(
                {
                    "kind": "shape",
                    "severity": sev,
                    "summary": summary[:200],
                    "file": fpath,
                    "source": rev.file,
                }
            )

    payload = {
        "ticket": store.ticket,
        "collected_at": utc_now(),
        "candidates": candidates,
    }
    store.write_json("harvest.json", payload)
    return {"valid": True, "errors": [], **payload}


def promote_checklists(store: TicketStore, checklists_root: Path, *, max_lines: int = 15) -> list[str]:
    """Promote harvested review defect shapes into compact `<=max_lines` domain checklists under `checklists_root`."""
    data = store.read_json("harvest.json")
    if not data:
        data = collect_harvest(store)
    candidates = data.get("candidates", []) if isinstance(data, dict) else []
    by_domain: dict[str, list[tuple[str, str]]] = {}
    for item in candidates:
        if not isinstance(item, dict) or item.get("kind") != "shape":
            continue
        fpath = str(item.get("file", "")).strip()
        summary = str(item.get("summary", "")).strip()
        if not summary or not fpath:
            continue
        stem = re.sub(r"[^a-z0-9_-]+", "-", Path(fpath).stem.lower()).strip("-") or "general"
        by_domain.setdefault(stem, []).append((fpath, summary))

    risk_data = store.read_json("risk.json")
    risk_triggers = sorted(
        {str(t).strip().lower() for t in (risk_data.get("triggers") or []) if str(t).strip()}
    ) if isinstance(risk_data, dict) else []

    written: list[str] = []
    if not by_domain:
        return written
    checklists_root.mkdir(parents=True, exist_ok=True)
    for stem, entries in sorted(by_domain.items()):
        md = checklists_root / f"{stem}.md"
        existing_lines = md.read_text(encoding="utf-8", errors="replace").splitlines() if md.is_file() else []
        if not existing_lines:
            globs = sorted({f"**/{Path(fp).name}" for fp, _ in entries})
            existing_lines = [f"<!-- globs: {', '.join(globs)} -->"]
            if risk_triggers:
                existing_lines.append(f"<!-- risk_triggers: {', '.join(risk_triggers[:6])} -->")
            existing_lines.append(f"# Checklist: {stem}")
        existing_set = {ln.strip() for ln in existing_lines}
        for _, summary in entries:
            if scan_privacy(summary):
                continue
            bullet = f"- {summary}"
            if bullet not in existing_set and len(existing_lines) < max_lines:
                existing_lines.append(bullet)
                existing_set.add(bullet)
        md.write_text("\n".join(existing_lines[:max_lines]) + "\n", encoding="utf-8")
        written.append(str(md))
    return written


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
