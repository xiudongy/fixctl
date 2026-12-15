"""Acceptance criteria (`ac.json`), freezing, digest verification, and base-vs-fix evaluation."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fixctl.core.state import TicketState, TicketStore, utc_now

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
    scenario: str = ""
    submission: bool = False
    role: str = ""

    def effective_required_level(self) -> str:
        return self.required_level or self.level

    def to_dict(self) -> dict[str, Any]:
        # Preserve the original wire format so optional additions do not change legacy hashes.
        out = vars(self).copy()
        for key in ("role", "submission", "scenario", "controls", "required_level", "target_files"):
            if not out[key]:
                del out[key]
            elif isinstance(out[key], tuple):
                out[key] = list(out[key])
        return out

    @staticmethod
    def from_dict(d: dict[str, Any]) -> AcItem:
        raw_targets = d.get("target_files")
        controls = d.get("controls", [])
        targets = (
            tuple(str(x).strip() for x in raw_targets if str(x).strip())
            if isinstance(raw_targets, list)
            else ()
        )
        return AcItem(
            id=str(d.get("id", "")).strip(),
            kind=str(d.get("kind", "defect")).strip().lower(),
            description=str(d.get("description", "")).strip(),
            level=str(d.get("level", "unit")).strip().lower(),
            required_level=str(d.get("required_level", "")).strip().lower(),
            target_files=targets,
            role=str(d.get("role", "")).strip(),
            submission=d.get("submission") is True,
            scenario=str(d.get("scenario", "")).strip(),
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
    gaps: tuple[str, ...] = ()

    @property
    def level_gap(self) -> bool:
        return LEVEL_RANK.get(self.measured_level, 0) < LEVEL_RANK.get(self.ac.effective_required_level(), 1)

    @property
    def only_level_gap(self) -> bool:
        return bool(self.gaps) and all(
            gap in (f"base: {level_error(self.ac)}", f"fix: {level_error(self.ac)}") for gap in self.gaps
        )


def level_error(item: AcItem) -> str:
    return f"requires {item.effective_required_level()} proof"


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
        if "scenario" in entry and (not isinstance(entry["scenario"], str) or not item.scenario):
            errors.append(f"{item.id}: scenario must be a nonempty string")
        if "role" in entry and (
            not isinstance(entry["role"], str)
            or not item.role
            or item.effective_required_level() not in ("ui", "e2e")
        ):
            errors.append(f"{item.id}: role must name the expected UI role")
        if not isinstance(entry.get("submission", False), bool) or (
            item.submission and item.effective_required_level() not in ("ui", "e2e")
        ):
            errors.append(f"{item.id}: submission requires UI or e2e proof")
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
            if isinstance(obj.get("ui"), dict):
                results[ac_id]["ui"] = obj["ui"]
            if "scenario" in obj:
                results[ac_id]["scenario"] = obj["scenario"]
            if isinstance(obj.get("controls"), dict):
                results[ac_id]["controls"] = {k: v is True for k, v in obj["controls"].items()}
    return results


def failed_controls(item: AcItem, observation: dict[str, Any]) -> list[str]:
    checks = observation.get("controls")
    return [c for c in item.controls if not isinstance(checks, dict) or checks.get(c) is not True]


def valid_log(store: TicketStore, side: dict[str, Any]) -> bool:
    name = side.get("log")
    if not isinstance(name, str) or not name.startswith("logs/"):
        return False
    path = store.path(name)
    if path.is_symlink() or path.parent != store.path("logs") or not path.is_file():
        return False
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest() == side.get("log_sha256")


def observation_error(item: AcItem, side: str, obs: dict[str, Any], capture_dir: Path | None = None) -> str:
    """Check the observation independently of its business pass/fail result."""
    if not isinstance(obs, dict) or obs.get("status") not in ("pass", "fail"):
        return "missing or incomplete observation"
    if missing := failed_controls(item, obs):
        return f"failed or missing controls: {', '.join(missing)}"
    if item.scenario and obs.get("scenario") != item.scenario:
        return "wrong or missing scenario"
    level = item.effective_required_level()
    if LEVEL_RANK.get(str(obs.get("level")), 0) < LEVEL_RANK.get(level, 1):
        return level_error(item)
    if level not in ("ui", "e2e") and obs.get("level") not in ("ui", "e2e"):
        return ""
    ui = obs.get("ui")
    if not isinstance(ui, dict) or ui.get("mode") != "live" or ui.get("side") != side:
        return "requires live UI evidence for this side"
    if not all(isinstance(ui.get(k), str) and ui[k].strip() for k in ("role", "action", "outcome")):
        return "missing role, action or business outcome"
    if item.role and ui["role"] != item.role:
        return "wrong UI role"
    if not re.fullmatch(r"/(?!/)[^?#\s]*", str(ui.get("page", ""))):
        return "missing or unsanitized page"
    if (item.submission or ui.get("submission")) and (
        ui.get("network") is not True or ui.get("persisted") is not True
    ):
        return "submission lacks a network result or persistence check"
    name = ui.get("capture")
    if not capture_dir or not isinstance(name, str) or not re.fullmatch(r"[\w-]+\.png", name):
        return "missing UI capture"
    shot = capture_dir / name
    if capture_dir.is_symlink() or shot.is_symlink() or not shot.is_file():
        return "missing UI capture"
    with shot.open("rb") as stream:
        header = stream.read(24)
        if not header.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") or len(header) != 24:
            return "invalid UI capture"
        stream.seek(-12, 2)
        if stream.read() != b"\x00\x00\x00\x00IEND\xaeB\x60\x82":
            return "invalid UI capture"
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != ui.get("sha256"):
            return "changed UI capture"
    return ""


def capture_dir(store: TicketStore, record: dict[str, Any], side: str) -> Path | None:
    lifecycle = record.get("lifecycle")
    run = lifecycle.get("run_id") if isinstance(lifecycle, dict) else None
    if not isinstance(run, str) or not re.fullmatch(r"[\w-]+", run) or record.get("log") != f"logs/{run}.log":
        return None
    return store.path(f"logs/{run}-{side}")


def counterexamples(store: TicketStore, state: TicketState) -> dict[str, list[str]]:
    """Use explicit AC references only. Never infer an AC from a finding's prose."""
    conflicts: dict[str, list[str]] = {}
    for review in state.reviews:
        if (
            review.kind == "plan"
            or review.head != state.head_sha
            or review.round <= state.facts.get("superseded_round", 0)
        ):
            continue
        data = store.read_json(review.file)
        if (
            data.get("head") != review.head
            or data.get("review_id", review.id) != review.id
            or data.get("kind", review.kind) != review.kind
            or not isinstance(data.get("findings"), list)
        ):
            continue
        for f in data["findings"]:
            if (
                isinstance(f, dict)
                and str(f.get("severity")).strip().lower() != "note"
                and isinstance(f.get("ac"), str)
            ):
                conflicts.setdefault(f["ac"], []).append(f"{review.id}:{f.get('id')}")
    for gate in state.gates:
        if gate.step == "evidence" and gate.head == state.head_sha and not gate.passed:
            for ac, ref in gate.details.get("counterexamples", []):
                conflicts.setdefault(ac, []).append(ref)
    return conflicts


def evaluate_rows(
    items: list[AcItem],
    base_measured: dict[str, dict[str, Any]],
    fix_measured: dict[str, dict[str, Any]],
    *,
    captures: dict[str, Path | None] | None = None,
    conflicts: dict[str, list[str]] | None = None,
    receipt_errors: tuple[str, ...] = (),
) -> list[AcRow]:
    rows = []
    for ac in items:
        if ac.withdrawn or ac.unproven:
            status = "skip" if ac.withdrawn else "missing"
            rows.append(
                AcRow(
                    ac,
                    status,
                    status,
                    ac.level,
                    bool(ac.withdrawn),
                    "withdrawn" if ac.withdrawn else "unproven",
                )
            )
            continue
        b, f = base_measured.get(ac.id, {}), fix_measured.get(ac.id, {})
        before, after = b.get("status", "missing"), f.get("status", "missing")
        gaps = [
            f"{side}: {error}"
            for side, obs in (("base", b), ("fix", f))
            if (error := observation_error(ac, side, obs, (captures or {}).get(side)))
        ]
        gaps.extend(receipt_errors)
        gaps.extend(f"counterexample {ref}" for ref in (conflicts or {}).get(ac.id, []))
        met = not gaps and before == ("fail" if ac.kind == "defect" else "pass") and after == "pass"
        rows.append(
            AcRow(
                ac,
                before,
                after,
                f.get("level") or b.get("level") or ac.level,
                met,
                f.get("detail") or b.get("detail", ""),
                tuple(gaps),
            )
        )
    return rows


def adjudicate(
    store: TicketStore,
    state: TicketState,
    items: list[AcItem],
    proof: dict[str, Any],
    *,
    inputs_changed: bool = False,
) -> list[AcRow]:
    sides = {s: value if isinstance(value := proof.get(s), dict) else {} for s in ("base", "fix")}
    errors = ["verification inputs changed"] if inputs_changed else []
    for side, record in sides.items():
        if ("log_sha256" in record or ("input_digest" in proof and record)) and not valid_log(store, record):
            errors.append(f"{side}: missing or changed log")
    if proof.get("ac_digest") and proof["ac_digest"] != ac_digest(items):
        errors.append("ACs changed")
    if proof.get("scripts_digest") and proof["scripts_digest"] != check_scripts_digest(store):
        errors.append("scripts changed")
    if proof.get("base_sha") and proof["base_sha"] != state.base_sha:
        errors.append("base changed")
    return evaluate_rows(
        items,
        sides["base"].get("acs") or {},
        sides["fix"].get("acs") or {},
        captures={s: capture_dir(store, r, s) for s, r in sides.items()},
        conflicts=counterexamples(store, state),
        receipt_errors=tuple(errors),
    )
