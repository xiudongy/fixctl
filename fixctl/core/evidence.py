"""Identity of verification inputs and local evidence. Never execute a harvested command."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig
from fixctl.core.git_ops import changed_files, is_test_file
from fixctl.core.state import TicketState, TicketStore


def input_digest(cfg: FixctlConfig, state: TicketState) -> str:
    """Include overlaid regression tests, runner configuration and project environment identity."""
    h = hashlib.sha256(repr((cfg.verifier, cfg.packages, cfg.worktree_setup_cmd)).encode())
    if state.head_sha and state.base_sha and state.head_sha != state.base_sha and state.worktree:
        wt = Path(state.worktree)
        for rel in sorted(changed_files(wt, state.base_sha, state.head_sha)):
            if is_test_file(rel, cfg.package_for_file(rel).test_globs):
                path = wt / rel
                h.update(rel.encode() + b"\0")
                h.update(hashlib.sha256(path.read_bytes()).digest() if path.is_file() else b"deleted")
    return h.hexdigest()


def valid_log(store: TicketStore, side: dict[str, Any]) -> bool:
    name = side.get("log")
    if not isinstance(name, str) or not name.startswith("logs/"):
        return False
    path = store.path(name)
    if path.is_symlink() or path.parent != store.path("logs") or not path.is_file():
        return False
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest() == side.get("log_sha256")
