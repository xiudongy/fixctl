"""Ask the owning tool manager to upgrade, then sync using the new interpreter."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from fixctl import __version__
from fixctl.errors import Blocked
from fixctl.integrations import detected, plan_install
from fixctl.preflight import inspect_repo
from fixctl.store import Record, run, settings

# Each manager provides its own receipt, environment directory and upgrade command.
MANAGERS = {
    "uv": ("uv-receipt.toml", ("uv", "tool", "dir"), ("uv", "tool", "upgrade", "--reinstall", "fixctl")),
    "pipx": (
        "pipx_metadata.json",
        ("pipx", "environment", "--value", "PIPX_LOCAL_VENVS"),
        ("pipx", "upgrade", "fixctl"),
    ),
}


def manager() -> str | None:
    prefix = Path(sys.prefix).resolve()
    if prefix.name != "fixctl" or not Path(__file__).resolve().is_relative_to(prefix):
        return None  # Source checkout or editable install.
    return next((name for name, (receipt, _, _) in MANAGERS.items() if (prefix / receipt).is_file()), None)


def upgrade(root: Path, owner: str) -> Record:
    _, locate, command = MANAGERS[owner]
    sync = (sys.executable, "-I", "-m", "fixctl", "--repo", str(root), "update", "--sync-only")
    # Run outside the target checkout so its local settings do not drive the upgrade.
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        try:
            directory = Path(run(cwd, *locate))
            if (directory / "fixctl").resolve() != Path(sys.prefix).resolve():
                raise Blocked(
                    "MANAGER_MISMATCH",
                    "Wrong tool directory",
                    "Check the tool environment or run fixctl update --sync-only.",
                )
            run(cwd, *command, timeout=300)
        except Blocked:
            raise
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            action = f"Check the install source and run {' '.join(command)} manually."
            raise Blocked("UPGRADE_FAILED", f"{owner} could not upgrade fixctl", action) from exc
        try:
            result = json.loads(run(cwd, *sync, timeout=300))
            result["cli"] = dict(manager=owner, action="upgraded", previous_version=__version__)
            return result
        except (ValueError, TypeError, OSError, subprocess.TimeoutExpired) as exc:
            action = "Run fixctl doctor and retry fixctl update --sync-only."
            raise Blocked("SYNC_FAILED", "CLI upgraded but project sync failed", action) from exc


def update(root: Path, sync_only: bool, dry_run: bool) -> Record:
    settings(root)
    # Validate every destination before performing any writes.
    plans = {name: plan_install(root, name) for name in detected(root)}
    owner = manager()
    if owner and not sync_only and not dry_run:
        return upgrade(root, owner)
    cli: Record = dict(manager=owner, action="skip" if sync_only else "upgrade")
    if not owner and not sync_only:
        action = "Update the CLI from its original source, then run fixctl update --sync-only."
        cli.update(action="manual", next_action=action)
    changes = {name: plan.report for name, plan in plans.items()}
    if not dry_run:
        for plan in plans.values():
            plan.apply()
    diagnostics = inspect_repo(root, integrations=changes if dry_run else None)
    return dict(cli=cli, dry_run=dry_run, integrations=changes, diagnostics=diagnostics)
