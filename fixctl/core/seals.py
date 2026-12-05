"""Cryptographic Agent Seals: verify reviewer outputs and fixer commits were not tampered with."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig
from fixctl.core.models import GovernanceProfile
from fixctl.core.state import TicketState, TicketStore, utc_now


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def seals_enforced(cfg: FixctlConfig) -> bool:
    """Seals are enforced when enabled by `strict` profile (non-bypassable by env var),
    or when runtime hooks set `FIXCTL_AGENT_SEALS=1`."""
    if not cfg.governance.agent_seals:
        return False
    if cfg.governance.profile == GovernanceProfile.STRICT:
        return True
    env = os.environ.get("FIXCTL_AGENT_SEALS")
    if env == "0":
        return False
    return env == "1"


def record_file_seal(store: TicketStore, filename: str, agent: str = "reviewer") -> str:
    """Record SHA-256 of a review file when the reviewer subagent finishes."""
    target = store.path(filename)
    if not target.is_file():
        raise FileNotFoundError(f"Cannot seal missing file: {target}")
    digest = sha256_file(target)
    with store.transaction() as state:
        state.seals.setdefault("files", {})[filename] = {
            "sha256": digest,
            "agent": agent,
            "at": utc_now(),
        }
    return digest


def record_head_seal(store: TicketStore, head_sha: str, agent: str = "fixer") -> None:
    """Record the git HEAD left by a fixer subagent when it finishes."""
    if not head_sha:
        return
    with store.transaction() as state:
        heads: list[dict[str, Any]] = state.seals.setdefault("heads", [])
        if all(h.get("sha") != head_sha for h in heads):
            heads.append({"sha": head_sha, "agent": agent, "at": utc_now()})
        state.seals["last_fixer"] = {"sha": head_sha, "agent": agent, "at": utc_now()}


def verify_file_seal(store: TicketStore, state: TicketState, filename: str) -> tuple[bool, str]:
    target = store.path(filename)
    if not target.is_file():
        return False, f"review file {filename} is missing"
    sealed = (state.seals.get("files") or {}).get(filename)
    if not isinstance(sealed, dict) or not sealed.get("sha256"):
        return False, f"{filename} has no reviewer seal (SubagentStop hook did not record it)"
    current = sha256_file(target)
    if current != sealed["sha256"]:
        return (
            False,
            f"{filename} was modified after the reviewer finished "
            f"(expected {sealed['sha256'][:12]}, got {current[:12]})",
        )
    return True, ""


def verify_head_seal(state: TicketState, head_sha: str) -> tuple[bool, str]:
    heads = state.seals.get("heads") or []
    if any(isinstance(h, dict) and h.get("sha") == head_sha for h in heads):
        return True, ""
    return False, f"commit {head_sha[:10]} has no fixer seal (only the fixer agent may commit code)"
