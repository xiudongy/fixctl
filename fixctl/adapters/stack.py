"""Language-agnostic single-repo & monorepo stack auto-detection and thin presets."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fixctl.core.config import FixctlConfig, ForgeConfig, PackageConfig, TrackerConfig, VerifierConfig
from fixctl.core.git_ops import detect_default_branch, detect_github_repo

EXCLUDED_DIRS = frozenset(
    {"node_modules", ".git", ".fixctl", ".venv", "venv", "dist", "build", "target", "__pycache__"}
)


def _has_js_test_signals(pkg_json: Path) -> bool:
    try:
        data = json.loads(pkg_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    deps = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
    scripts = data.get("scripts") or {}
    return bool(
        {"vitest", "jest", "mocha", "ava", "playwright", "@playwright/test"} & set(deps) or "test" in scripts
    )


def _detect_js_preset(pkg_dir: Path, repo_root: Path) -> PackageConfig:
    pkg_json = pkg_dir / "package.json"
    name = pkg_dir.name
    runner = "npm"
    if (pkg_dir / "pnpm-lock.yaml").is_file() or (repo_root / "pnpm-lock.yaml").is_file():
        runner = "pnpm"
    elif (pkg_dir / "yarn.lock").is_file() or (repo_root / "yarn.lock").is_file():
        runner = "yarn"

    # `npm exec` requires `--` before forwarding flags to the underlying tool
    exec_prefix = "npm exec --" if runner == "npm" else f"{runner} exec"
    test_cmd = f"{runner} test"
    related_cmd = ""
    try:
        data = json.loads(pkg_json.read_text(encoding="utf-8"))
        name = str(data.get("name") or name).lstrip("@").replace("/", "-")
        deps = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
        scripts = data.get("scripts") or {}
        if "vitest" in deps:
            test_cmd = f"{exec_prefix} vitest run --reporter=junit --outputFile={{junit}}"
            related_cmd = (
                f"{exec_prefix} vitest related {{files}} --run --reporter=junit --outputFile={{junit}}"
            )
        elif "jest" in deps:
            test_cmd = f"{exec_prefix} jest --ci"
            related_cmd = f"{exec_prefix} jest --ci --findRelatedTests {{files}}"
        elif "test" in scripts:
            test_cmd = f"{runner} test"
    except (OSError, ValueError):
        pass

    return PackageConfig(
        name=name,
        path=".",
        preset="typescript",
        test_cmd=test_cmd,
        related_cmd=related_cmd,
    )


def _detect_python_preset(pkg_dir: Path, repo_root: Path) -> PackageConfig:
    has_uv = (pkg_dir / "uv.lock").is_file() or (repo_root / "uv.lock").is_file()
    prefix = "uv run pytest" if has_uv else "pytest"
    return PackageConfig(
        name=pkg_dir.name,
        path=".",
        preset="python",
        test_cmd=f"{prefix} -q --junitxml={{junit}}",
        related_cmd=f"{prefix} -q --junitxml={{junit}} {{files}}",
    )


def _detect_java_preset(pkg_dir: Path, repo_root: Path) -> PackageConfig:
    if (pkg_dir / "pom.xml").is_file():
        mvn = "./mvnw" if ((pkg_dir / "mvnw").is_file() or (repo_root / "mvnw").is_file()) else "mvn"
        return PackageConfig(
            name=pkg_dir.name,
            path=".",
            preset="java",
            test_cmd=f"{mvn} -q test",
            junit_path="target/surefire-reports",
        )
    gradle = (
        "./gradlew" if ((pkg_dir / "gradlew").is_file() or (repo_root / "gradlew").is_file()) else "gradle"
    )
    return PackageConfig(
        name=pkg_dir.name,
        path=".",
        preset="java",
        test_cmd=f"{gradle} test",
        junit_path="build/test-results/test",
    )


def _detect_go_preset(pkg_dir: Path) -> PackageConfig:
    return PackageConfig(
        name=pkg_dir.name,
        path=".",
        preset="go",
        test_cmd="go test -json ./...",
    )


def detect_package(pkg_dir: Path, rel_path: str = ".", repo_root: Path | None = None) -> PackageConfig | None:
    """Detect the language stack of a single directory and return a thin PackageConfig preset."""
    root = repo_root or pkg_dir
    has_py = (
        (pkg_dir / "pyproject.toml").is_file()
        or (pkg_dir / "pytest.ini").is_file()
        or (pkg_dir / "setup.py").is_file()
    )
    has_pkg_json = (pkg_dir / "package.json").is_file()

    detected: PackageConfig | None = None
    if has_pkg_json and (not has_py or _has_js_test_signals(pkg_dir / "package.json")):
        detected = _detect_js_preset(pkg_dir, root)
    elif has_py:
        detected = _detect_python_preset(pkg_dir, root)
    elif (pkg_dir / "go.mod").is_file():
        detected = _detect_go_preset(pkg_dir)
    elif (
        (pkg_dir / "pom.xml").is_file()
        or (pkg_dir / "build.gradle").is_file()
        or (pkg_dir / "build.gradle.kts").is_file()
    ):
        detected = _detect_java_preset(pkg_dir, root)

    if detected is None:
        return None
    name = detected.name if rel_path == "." else rel_path.replace("/", "-")
    return PackageConfig(
        name=name,
        path=rel_path,
        preset=detected.preset,
        test_cmd=detected.test_cmd,
        related_cmd=detected.related_cmd,
        junit_path=detected.junit_path,
        prod_globs=detected.prod_globs,
        test_globs=detected.test_globs,
    )


def _is_excluded_rel(rel: str) -> bool:
    parts = Path(rel).parts
    return any(p in EXCLUDED_DIRS or p.startswith(".") for p in parts)


def _discover_monorepo_dirs(repo_root: Path) -> list[str]:
    """Discover child package directories for common monorepo layouts, excluding node_modules and hidden dirs."""
    candidates: set[str] = set()

    def add_glob(glob_pat: str) -> None:
        if not glob_pat or glob_pat.startswith("!"):
            return
        for p in repo_root.glob(glob_pat):
            if p.is_dir():
                rel = p.relative_to(repo_root).as_posix()
                if rel != "." and not _is_excluded_rel(rel):
                    candidates.add(rel)

    pnpm_ws = repo_root / "pnpm-workspace.yaml"
    if pnpm_ws.is_file():
        for raw in pnpm_ws.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^\s*-\s*['\"]?([^'\"#]+)['\"]?", raw)
            if m:
                add_glob(m.group(1).strip())

    root_pkg = repo_root / "package.json"
    if root_pkg.is_file():
        try:
            data = json.loads(root_pkg.read_text(encoding="utf-8"))
            ws = data.get("workspaces")
            globs = ws.get("packages", []) if isinstance(ws, dict) else (ws if isinstance(ws, list) else [])
            for g in globs:
                if isinstance(g, str):
                    add_glob(g)
        except (OSError, ValueError):
            pass

    go_work = repo_root / "go.work"
    if go_work.is_file():
        for raw in go_work.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^\s*(?:use\s+)?(\./[^\s)]+)", raw)
            if m:
                rel = m.group(1)[2:]
                if (repo_root / rel).is_dir() and not _is_excluded_rel(rel):
                    candidates.add(rel)

    for top in ("apps", "packages", "services"):
        base = repo_root / top
        if base.is_dir():
            for child in sorted(base.iterdir()):
                if child.is_dir() and not _is_excluded_rel(child.relative_to(repo_root).as_posix()):
                    candidates.add(child.relative_to(repo_root).as_posix())

    return sorted(candidates)


def detect_repo_config(repo_root: Path) -> FixctlConfig:
    """Inspect a Git repository and produce a ready-to-use `.fixctl.toml` FixctlConfig."""
    repo_root = repo_root.resolve()
    gh_repo = detect_github_repo(repo_root)
    default_branch = detect_default_branch(repo_root)

    packages: list[PackageConfig] = []
    for rel in _discover_monorepo_dirs(repo_root):
        pkg = detect_package(repo_root / rel, rel, repo_root=repo_root)
        if pkg is not None:
            packages.append(pkg)

    if not packages:
        root_pkg = detect_package(repo_root, ".", repo_root=repo_root)
        packages.append(
            root_pkg
            if root_pkg is not None
            else PackageConfig(name=repo_root.name, path=".", preset="custom")
        )

    verifier = VerifierConfig(mode="worktree")
    for compose_name in ("docker-compose.test.yml", "docker-compose.test.yaml"):
        if (repo_root / compose_name).is_file():
            verifier = VerifierConfig(
                mode="ephemeral",
                up=f"docker compose -f {compose_name} -p fixctl-{{run_id}} up -d --wait",
                down=f"docker compose -f {compose_name} -p fixctl-{{run_id}} down -v",
            )
            break

    provider = "github" if gh_repo else "local"
    return FixctlConfig(
        repo_root=repo_root,
        project_name=repo_root.name,
        default_branch=default_branch,
        tracker=TrackerConfig(provider=provider, repo=gh_repo),
        forge=ForgeConfig(provider=provider, repo=gh_repo, draft_pr=True),
        verifier=verifier,
        packages=tuple(packages),
    )
