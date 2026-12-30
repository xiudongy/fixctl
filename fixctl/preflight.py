"""Read-only checkout inspection, plus a separate opt-in setup trial."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from uuid import uuid4

from fixctl.errors import Blocked
from fixctl.proof import execute
from fixctl.store import Record, git, origin, read, require, reviewer_command, settings, use_seals

RUNTIMES = {
    "claude": (".claude", "commands", "settings.json"),
    "codex": (".codex", "prompts", "hooks.json"),
    "antigravity": (".agents", "workflows", "hooks.json"),
}


def runtime_files(root: Path) -> list[str]:
    installed = []
    for name, (folder, _, conf) in RUNTIMES.items():
        directory = root / folder
        if (directory / "skills/fixctl/SKILL.md").is_file() and (directory / conf).is_file():
            installed.append(name)
    return installed


def detect(path: Path) -> Record:
    def regular(name: str) -> bool:
        file = path / name
        return file.is_file() and not file.is_symlink()

    suggestions = []
    if any(
        regular(name)
        for name in ("pyproject.toml", "pytest.ini", "setup.py", "setup.cfg", "requirements.txt")
    ):
        suggestions.append(dict(runner="pytest", command="python3 -m pytest", executable="python3"))
    if regular("package.json"):
        pkg = read(path / "package.json")
        manager = next(
            (
                m
                for f, m in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"))
                if regular(f)
            ),
            "npm",
        )
        if (pkg.get("scripts") or {}).get("test"):
            suggestions.append(dict(runner="package", command=manager + " test", executable=manager))
        suggestions.append(dict(runner="node", command="node --test", executable="node"))
    for file, cmd in (
        ("pom.xml", "mvn test"),
        ("build.gradle", "gradle test"),
        ("build.gradle.kts", "gradle test"),
        ("go.mod", "go test ./..."),
        ("Cargo.toml", "cargo test"),
    ):
        if regular(file):
            suggestions.append(dict(runner="project", command=cmd, executable=cmd.split()[0]))
    for suggestion in suggestions:
        suggestion["on_path"] = bool(shutil.which(suggestion["executable"]))
    return dict(suggestions=suggestions)


def inspect_repo(root: Path, runtime: str | None) -> Record:
    configured = (root / ".fixctl.toml").exists()
    cfg = settings(root) if configured else {}
    project = cfg.get("project", {})
    try:
        branch = git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").removeprefix("origin/")
    except ValueError:
        branch = None
    try:
        repo = origin(root)
    except ValueError:
        repo = None
    try:
        commit = git(root, "rev-parse", "--verify", "HEAD")
    except ValueError:
        commit = None
    paths = {root}
    for name in ("apps", "packages", "services"):
        parent = root / name
        if parent.is_dir() and not parent.is_symlink():
            paths.update(
                p
                for p in parent.iterdir()
                if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")
            )
    configured_paths = {str(Path(p.get("path", "."))) for p in cfg.get("packages", []) if p.get("test_cmd")}
    if cfg.get("test_command"):
        configured_paths.add(".")
    warnings = []
    for rel in configured_paths:
        p = (root / rel).resolve()
        if not Path(rel).is_absolute() and p.is_relative_to(root) and p.is_dir():
            paths.add(p)
        else:
            warnings.append("CHECK_PACKAGE_PATH")
    packages = []
    for path in sorted(paths):
        info = detect(path)
        rel = str(path.relative_to(root))
        if rel == "." or info["suggestions"] or rel in configured_paths:
            packages.append(dict(path=rel, configured=rel in configured_paths, **info))
    installed = runtime_files(root)
    reviewer = bool(reviewer_command(root))
    sealed = use_seals(cfg)
    if not commit:
        warnings.append("NO_COMMIT")
    if not configured:
        warnings.append("RUN_INIT")
    if not configured_paths:
        warnings.append("SUPPLY_TEST_COMMAND_OR_TESTS_SH")
    if branch and branch != project.get("default_branch", "main"):
        warnings.append("CHECK_DEFAULT_BRANCH")
    if not repo or not shutil.which("gh"):
        warnings.append("GITHUB_UNAVAILABLE_USE_OFFLINE")
    if runtime and runtime not in installed:
        warnings.append("INSTALL_RUNTIME")
    if sealed or not reviewer:
        warnings.append(
            "VERIFY_NAMED_HOST_EVENTS"
            if installed
            else "CONFIGURE_NAMED_HOST"
            if sealed
            else "CONFIGURE_INDEPENDENT_REVIEW"
        )
    return dict(
        configured=configured,
        head=commit,
        github_repo=repo,
        remote_default=branch,
        default_branch=project.get("default_branch", "main"),
        packages=packages,
        setup_configured=bool(project.get("worktree_setup_cmd")),
        runtime_files=installed,
        review=dict(require_seals=sealed, external_configured=reviewer),
        unverified=[
            "clean_checkout",
            "dependencies",
            "test_execution",
            "host_events",
            "reviewer",
            "github_access",
        ],
        warnings=warnings,
    )


def check_setup(root: Path, status: Record) -> None:
    """Explicit opt-in only. No preflight result ever satisfies verification."""
    cfg = settings(root)
    commit = status["head"]
    require(commit, "Commit a base before checking setup")
    setup = cfg.get("project", {}).get("worktree_setup_cmd")
    with tempfile.TemporaryDirectory() as tmp:
        checkout = Path(tmp).resolve() / "checkout"
        git(root, "worktree", "add", "--detach", str(checkout), commit)
        try:
            if setup:
                env = dict(
                    os.environ,
                    FIXCTL_REPO_ROOT=str(root),
                    FIXCTL_RUN_ID=uuid4().hex,
                    FIXCTL_SIDE="base",
                    PYTHONDONTWRITEBYTECODE="1",
                )
                timeout = cfg.get("verifier", {}).get("timeout_seconds", 300)
                if execute(["bash", "-c", setup], checkout, env, timeout, Path(tmp) / "setup.log") != 0:
                    raise Blocked(
                        "SETUP_FAILED",
                        "Clean checkout setup failed",
                        "Check project.worktree_setup_cmd and retry init --check-setup.",
                    )
            require(
                git(checkout, "status", "--porcelain=v2", "--branch").splitlines()
                == [f"# branch.oid {commit}", "# branch.head (detached)"],
                "Setup changed the checkout",
            )
        finally:
            git(root, "worktree", "remove", "--force", str(checkout))
    status["unverified"].remove("clean_checkout")
    status["clean_checkout"] = dict(commit=commit, setup="passed" if setup else "not_configured")
