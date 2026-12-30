"""Upgrade through the owning tool manager, then sync using the new interpreter."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from fixctl import __version__
from fixctl.errors import Blocked
from fixctl.integrations import detected, integration
from fixctl.preflight import inspect_repo
from fixctl.store import Record, settings


def manager() -> str | None:
    prefix = Path(sys.prefix).resolve()
    if prefix.name != "fixctl" or not Path(__file__).resolve().is_relative_to(prefix):
        return None  # Source checkout or editable install.
    if (prefix / "uv-receipt.toml").is_file():
        return "uv"
    if (prefix / "pipx_metadata.json").is_file():
        return "pipx"
    return None


def upgrade(root: Path, owner: str) -> Record:
    locate, command = (
        (["uv", "tool", "dir"], ["uv", "tool", "upgrade", "--reinstall", "fixctl"])
        if owner == "uv"
        else (["pipx", "environment", "--value", "PIPX_LOCAL_VENVS"], ["pipx", "upgrade", "fixctl"])
    )
    with tempfile.TemporaryDirectory() as tmp:

        def run(args: list[str]) -> str:
            return subprocess.run(
                args, cwd=tmp, capture_output=True, text=True, check=True, timeout=300
            ).stdout

        try:
            directory = Path(run(locate).strip())
            if (directory / "fixctl").resolve() != Path(sys.prefix).resolve():
                raise Blocked(
                    "MANAGER_MISMATCH",
                    "Tool directory differs from the running CLI",
                    "Check the tool environment or run fixctl update --sync-only.",
                )
            run(command)
        except (subprocess.SubprocessError, OSError) as exc:
            raise Blocked(
                "UPGRADE_FAILED",
                f"{owner} could not upgrade fixctl",
                f"Check the original install source and run {' '.join(command)} manually.",
            ) from exc
        try:
            result = json.loads(
                run([sys.executable, "-I", "-m", "fixctl", "--repo", str(root), "update", "--sync-only"])
            )
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            raise Blocked(
                "SYNC_FAILED",
                "CLI upgraded but project sync failed",
                "Run fixctl doctor and retry fixctl update --sync-only.",
            ) from exc
    result["cli"] = dict(manager=owner, action="upgraded", previous_version=__version__)
    return result


def update(root: Path, sync_only: bool, dry_run: bool) -> Record:
    settings(root)
    # Validate all destinations before writing any integration or upgrading the tool.
    plans = {name: integration(root, name) for name in detected(root)}
    owner = manager()
    if owner and not sync_only and not dry_run:
        return upgrade(root, owner)
    cli: Record = dict(manager=owner, action="skip" if sync_only else "upgrade" if owner else "manual")
    if cli["action"] == "manual":
        cli["next_action"] = "Update the CLI from its original source, then run fixctl update --sync-only."
    if not dry_run:
        for name, plan in plans.items():
            if plan["needs_sync"]:
                integration(root, name, apply=True)
    return dict(cli=cli, dry_run=dry_run, integrations=plans, diagnostics=inspect_repo(root, None))
