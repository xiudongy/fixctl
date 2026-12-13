"""Acceptance criteria (`ac.json`), freezing, digest verification, and base-vs-fix evaluation."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fixctl.core.state import TicketStore, utc_now

AC_FILE = "ac.json"
AC_ID_RE = re.compile(r"^AC-\d+$")
VALID_KINDS = frozenset({"defect", "guard"})
VALID_LEVELS = frozenset({"unit", "api", "integration", "ui", "e2e", "job"})
LEVEL_RANK: dict[str, int] = {
    "unit": 1,
    "job": 1,
    "api": 2,
    "integration": 2,
    "ui": 3,
    "e2e": 3,
}


@dataclass(frozen=True)
class AcItem:
    id: str
    kind: str  # "defect" | "guard"
    description: str
    level: str = "unit"
    required_level: str = ""
    target_files: tuple[str, ...] = ()
    injected: str | None = None
    unproven: str | None = None
    withdrawn: str | None = None
    controls: tuple[str, ...] = ()

    def effective_required_level(self) -> str:
        return self.required_level or self.level

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "description": self.description,
            "level": self.level,
            "injected": self.injected,
            "unproven": self.unproven,
            "withdrawn": self.withdrawn,
        }
        if self.controls:
            out["controls"] = list(self.controls)
        if self.required_level:
            out["required_level"] = self.required_level
        if self.target_files:
            out["target_files"] = list(self.target_files)
        return out

    @staticmethod
    def from_dict(d: dict[str, Any]) -> AcItem:
        raw_targets = d.get("target_files")
        controls = d.get("controls", [])
        targets = tuple(str(x).strip() for x in raw_targets if str(x).strip()) if isinstance(raw_targets, list) else ()
        return AcItem(
            id=str(d.get("id", "")).strip(),
            kind=str(d.get("kind", "defect")).strip().lower(),
            description=str(d.get("description", "")).strip(),
            level=str(d.get("level", "unit")).strip().lower(),
            required_level=str(d.get("required_level", "")).strip().lower(),
            target_files=targets,
            controls=tuple(controls) if isinstance(controls, list) else (),
            injected=str(d["injected"]).strip() if d.get("injected") else None,
            unproven=str(d["unproven"]).strip() if d.get("unproven") else None,
            withdrawn=str(d["withdrawn"]).strip() if d.get("withdrawn") else None,
        )


@dataclass(frozen=True)
class AcRow:
    ac: AcItem
    base_status: str  # "pass" | "fail" | "skip" | "missing"
    fix_status: str
    measured_level: str
    met: bool
    note: str = ""


def load_acs(store: TicketStore) -> tuple[list[AcItem], list[str]]:
    """Parse `ac.json` and return `(items, validation_errors)`."""
    path = store.path(AC_FILE)
    if not path.is_file():
        return [], [f"missing {AC_FILE}"]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], [f"invalid JSON in {AC_FILE}: {exc}"]
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        return [], [f"{AC_FILE} must contain an 'items' list"]

    items: list[AcItem] = []
    errors: list[str] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw["items"]):
        if not isinstance(entry, dict):
            errors.append(f"ac.json items[{idx}] must be an object")
            continue
        item = AcItem.from_dict(entry)
        if "controls" in entry and (
            not item.controls
            or not all(isinstance(c, str) and re.fullmatch(r"[\w-]{1,64}", c) for c in item.controls)
            or len(set(item.controls)) != len(item.controls)
        ):
            errors.append(f"{item.id}: controls must list distinct nonempty control names")
        if not AC_ID_RE.match(item.id):
            errors.append(f"invalid AC id {item.id!r} (expected AC-1, AC-2, ...)")
        if item.id in seen:
            errors.append(f"duplicate AC id {item.id}")
        seen.add(item.id)
        if item.kind not in VALID_KINDS:
            errors.append(f"{item.id}: kind must be defect or guard (got {item.kind!r})")
        if not item.description:
            errors.append(f"{item.id}: description is required")
        if item.level not in VALID_LEVELS:
            errors.append(f"{item.id}: level must be one of {sorted(VALID_LEVELS)}")
        if item.required_level and item.required_level not in VALID_LEVELS:
            errors.append(f"{item.id}: required_level must be one of {sorted(VALID_LEVELS)}")
        items.append(item)

    if not any(i.kind == "defect" and not i.withdrawn for i in items):
        errors.append("ac.json must contain at least one active defect AC")
    return items, errors


def ac_digest(items: list[AcItem]) -> str:
    """Canonical SHA-256 digest of ALL ACs (both defect and guard) to detect post-freeze tampering."""
    all_items = [i.to_dict() for i in sorted(items, key=lambda x: x.id)]
    canonical = json.dumps(all_items, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def defect_digest(items: list[AcItem]) -> str:
    """Canonical SHA-256 digest of defect ACs (retained alongside full `ac_digest`)."""
    defects = [i.to_dict() for i in sorted(items, key=lambda x: x.id) if i.kind == "defect"]
    canonical = json.dumps(defects, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def check_scripts_digest(store: TicketStore) -> str:
    """Recursively hash all files under `repro/` and `proof/` so helper scripts cannot mutate after freeze."""
    h = hashlib.sha256()
    for subdir in ("repro", "proof"):
        root = store.path(subdir)
        if not root.is_dir():
            continue
        for fpath in sorted(p for p in root.rglob("*") if p.is_file()):
            rel = fpath.relative_to(store.dir).as_posix()
            h.update(rel.encode("utf-8"))
            h.update(b"\x00")
            h.update(fpath.read_bytes())
            h.update(b"\x00")
    return h.hexdigest()


def freeze_snapshot(store: TicketStore, items: list[AcItem]) -> dict[str, Any]:
    return {
        "frozen_at": utc_now(),
        "ac_digest": ac_digest(items),
        "defect_digest": defect_digest(items),
        "scripts_digest": check_scripts_digest(store),
        "defect_ids": [i.id for i in items if i.kind == "defect"],
        "guard_ids": [i.id for i in items if i.kind == "guard"],
    }


def verify_freeze(store: TicketStore, items: list[AcItem], frozen: dict[str, Any] | None) -> list[str]:
    if not frozen:
        return ["AC freeze snapshot missing (repro gate has not frozen ac.json)"]
    errors: list[str] = []
    if frozen.get("ac_digest") and ac_digest(items) != frozen.get("ac_digest"):
        errors.append(
            "ac.json (defect or guard ACs) changed after repro freeze; reopen repro via `fixctl resume --redo repro`"
        )
    elif defect_digest(items) != frozen.get("defect_digest"):
        errors.append(
            "defect ACs in ac.json changed after repro freeze; reopen repro via `fixctl resume --redo repro`"
        )
    if check_scripts_digest(store) != frozen.get("scripts_digest"):
        errors.append("verification scripts under repro/ or proof/ changed after repro freeze")
    return errors


def parse_ac_jsonl(path: Path) -> dict[str, dict[str, Any]]:
    """Parse newline-delimited JSON AC execution records (`ac.jsonl`)."""
    results: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return results
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        ac_id = str(obj.get("ac", "")).strip()
        status = str(obj.get("status", "")).strip().lower()
        if ac_id and status in ("pass", "fail", "skip"):
            if ac_id in results:
                results[ac_id] = {"status": "missing", "detail": "duplicate AC observations"}
                continue
            results[ac_id] = {
                "status": status,
                "level": str(obj.get("level", "unit")).strip().lower(),
                "detail": str(obj.get("detail", "")),
            }
            if isinstance(obj.get("controls"), dict):
                results[ac_id]["controls"] = {k: v is True for k, v in obj["controls"].items()}
    return results


def failed_controls(item: AcItem, observation: dict[str, Any]) -> list[str]:
    checks = observation.get("controls")
    return [c for c in item.controls if not isinstance(checks, dict) or checks.get(c) is not True]


def evaluate_rows(
    items: list[AcItem],
    base_measured: dict[str, dict[str, str]],
    fix_measured: dict[str, dict[str, str]],
) -> list[AcRow]:
    """Compare frozen ACs against measured `base` and `fix` outcomes."""
    rows: list[AcRow] = []
    for ac in items:
        if ac.withdrawn:
            rows.append(
                AcRow(
                    ac=ac,
                    base_status="skip",
                    fix_status="skip",
                    measured_level=ac.level,
                    met=True,
                    note="withdrawn",
                )
            )
            continue
        if ac.unproven:
            rows.append(
                AcRow(
                    ac=ac,
                    base_status="missing",
                    fix_status="missing",
                    measured_level=ac.level,
                    met=False,
                    note="unproven",
                )
            )
            continue
        b = base_measured.get(ac.id, {})
        f = fix_measured.get(ac.id, {})
        b_status = b.get("status", "missing")
        f_status = f.get("status", "missing")
        if failed_controls(ac, b):
            b_status = "invalid"
        if failed_controls(ac, f):
            f_status = "invalid"
        level = f.get("level") or b.get("level") or ac.level
        if ac.kind == "defect":
            met = b_status == "fail" and f_status == "pass"
        else:
            met = b_status == "pass" and f_status == "pass"
        rows.append(
            AcRow(
                ac=ac,
                base_status=b_status,
                fix_status=f_status,
                measured_level=level,
                met=met,
                note=f.get("detail", "") or b.get("detail", ""),
            )
        )
    return rows
