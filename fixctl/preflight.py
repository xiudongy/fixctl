"""Read-only checkout inspection, plus a separate opt-in setup trial."""

import shutil
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from fixctl import __version__
from fixctl.errors import Blocked
from fixctl.integrations import integration_reports, ready_runtimes
from fixctl.proof import check_environment, detached_checkout, execute, project_commands
from fixctl.store import Record, git, origin, read, require, reviewer_command, settings, use_seals

PYTHON_FILES = {"pyproject.toml", "pytest.ini", "setup.py", "setup.cfg", "requirements.txt"}
PACKAGE_MANAGERS = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "bun.lock": "bun"}
PROJECT_TESTS = {
    "pom.xml": "mvn test",
    "build.gradle": "gradle test",
    "build.gradle.kts": "gradle test",
    "go.mod": "go test ./...",
    "Cargo.toml": "cargo test",
}
UNVERIFIED = ("clean_checkout", "dependencies", "test_execution", "host_events", "reviewer", "github_access")


def suggestions(path: Path) -> list[Record]:
    def regular(name: str) -> bool:
        file = path / name
        return file.is_file() and not file.is_symlink()

    def suggest(runner: str, command: str) -> Record:
        executable = command.split()[0]
        return dict(
            runner=runner, command=command, executable=executable, on_path=bool(shutil.which(executable))
        )

    result = []
    if any(map(regular, PYTHON_FILES)):
        result.append(suggest("pytest", "python3 -m pytest"))
    if regular("package.json"):
        scripts = read(path / "package.json").get("scripts", {})
        require(isinstance(scripts, dict), "Invalid scripts in package.json")
        if scripts.get("test"):
            manager = next((m for file, m in PACKAGE_MANAGERS.items() if regular(file)), "npm")
            result.append(suggest("package", f"{manager} test"))
        result.append(suggest("node", "node --test"))
    result.extend(suggest("project", cmd) for file, cmd in PROJECT_TESTS.items() if regular(file))
    return result


def packages(root: Path, cfg: Record, warnings: list[str]) -> list[Record]:
    paths = {root}
    for parent in ("apps", "packages", "services"):
        directory = root / parent
        if directory.is_dir() and not directory.is_symlink():
            paths.update(
                p
                for p in directory.iterdir()
                if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")
            )
    configured = set()
    commands = project_commands(cfg)
    if not commands:
        warnings.append("SUPPLY_TEST_COMMAND_OR_TESTS_SH")
    for rel, _ in commands:
        path = (root / rel).resolve()
        if Path(rel).is_absolute() or not path.is_relative_to(root) or not path.is_dir():
            warnings.append("CHECK_PACKAGE_PATH")
            continue
        configured.add(path)
    result = []
    for path in sorted(paths | configured):
        package: Record = dict(path=str(path.relative_to(root)), configured=path in configured)
        try:
            package["suggestions"] = suggestions(path)
        except (OSError, ValueError):
            warnings.append("CHECK_PACKAGE_MANIFEST")
            package.update(suggestions=[], next_action="Inspect package.json.")
        if path == root or path in configured or package["suggestions"] or "next_action" in package:
            result.append(package)
    return result


def review_status(root: Path, cfg: Record, installed: list[str], warnings: list[str]) -> Record:
    sealed, external = use_seals(cfg), bool(reviewer_command(root))
    review: Record = dict(require_seals=sealed, external_configured=external)
    if external and not sealed:
        return review
    if installed:
        warnings.append("VERIFY_NAMED_HOST_EVENTS")
        review["next_action"] = "Confirm the host sends named agent and completion events."
    elif sealed:
        warnings.append("CONFIGURE_NAMED_HOST")
        review["next_action"] = "Run fixctl setup --runtime NAME and verify named host events."
    else:
        warnings.append("CONFIGURE_INDEPENDENT_REVIEW")
        review["next_action"] = (
            "Configure a trusted local git fixctl.reviewer command or install a named host with fixctl setup --runtime NAME."
        )
    return review


def inspect_repo(
    root: Path,
    runtime: str | None = None,
    *,
    run_setup: bool = False,
    integrations: dict[str, Record] | None = None,
) -> Record:
    configured = (root / ".fixctl.toml").exists()
    cfg = settings(root) if configured or run_setup else {}
    project = cfg.get("project", {})
    default = project.get("default_branch", "main")
    branch = repo = commit = None
    with suppress(ValueError):
        branch = git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").removeprefix("origin/")
    with suppress(ValueError):
        repo = origin(root)
    with suppress(ValueError):
        commit = git(root, "rev-parse", "--verify", "HEAD")
    tools = {name: bool(shutil.which(name)) for name in ("git", "gh", "bash")}
    warnings = []
    if not commit:
        warnings.append("NO_COMMIT")
    if not configured:
        warnings.append("RUN_SETUP")
    if branch and branch != default:
        warnings.append("CHECK_DEFAULT_BRANCH")
    if not repo or not tools["gh"]:
        warnings.append("GITHUB_UNAVAILABLE_USE_OFFLINE")

    integrations = (
        integration_reports(root)
        if integrations is None
        else {name: data.copy() for name, data in integrations.items()}
    )
    installed = ready_runtimes(integrations)
    for details in integrations.values():
        if "error" in details:
            warnings.append("INVALID_RUNTIME")
        if details.get("needs_sync"):
            warnings.append("SYNC_RUNTIME")
            details["next_action"] = "fixctl update --sync-only"
        if details.get("customized"):
            warnings.append("REVIEW_CUSTOMIZATIONS")
    if runtime and runtime not in integrations:
        warnings.append("INSTALL_RUNTIME")
        integrations[runtime] = dict(next_action=f"fixctl setup --runtime {runtime}")

    package_status = packages(root, cfg, warnings)
    review = review_status(root, cfg, installed, warnings)
    status: Record = dict(
        cli_version=__version__,
        config_version=cfg.get("version"),
        configured=configured,
        head=commit,
        github_repo=repo,
        remote_default=branch,
        default_branch=default,
        tools=tools,
        integrations=integrations,
        runtime_files=installed,
        packages=package_status,
        review=review,
        warnings=list(dict.fromkeys(warnings)),
        setup_configured=bool(project.get("worktree_setup_cmd")),
        unverified=list(UNVERIFIED),
    )
    if run_setup:
        require(commit, "Commit a base before checking setup")
        status["clean_checkout"] = check_setup(root, cfg, str(commit))
        status["unverified"].remove("clean_checkout")
    return status


def check_setup(root: Path, cfg: Record, commit: str) -> Record:
    """Explicit opt-in only. No preflight result ever satisfies verification."""
    setup = cfg.get("project", {}).get("worktree_setup_cmd")
    with detached_checkout(root, commit, "checkout") as checkout:
        if setup:
            env = check_environment(root, "base", uuid4().hex)
            timeout = cfg.get("verifier", {}).get("timeout_seconds", 300)
            if execute(["bash", "-c", setup], checkout, env, timeout, checkout.parent / "setup.log"):
                raise Blocked(
                    "SETUP_FAILED",
                    "Clean checkout setup failed",
                    "Check project.worktree_setup_cmd and retry fixctl doctor --run-setup.",
                )
    return dict(commit=commit, setup="passed" if setup else "not_configured")
