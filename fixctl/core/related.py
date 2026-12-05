"""3-ring language-agnostic related test discovery and baseline comparison."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig, PackageConfig
from fixctl.core.git_ops import (
    changed_files,
    diff_patch_lines,
    is_production_file,
    is_test_file,
    run_git,
)
from fixctl.core.test_parser import parse_test_output

SYMBOL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]{2,})"),
    re.compile(
        r"\b(?:export\s+)?(?:async\s+)?(?:function|class|const|interface|type)\s+([A-Za-z_][A-Za-z0-9_]{2,})"
    ),
    re.compile(r"\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_][A-Za-z0-9_]{2,})"),
    re.compile(
        r"\b(?:public|protected|private)?\s*(?:static\s+)?(?:class|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]{2,})"
    ),
)

IGNORE_SYMBOLS = frozenset(
    {
        "init",
        "main",
        "test",
        "setup",
        "teardown",
        "default",
        "index",
        "utils",
        "types",
        "config",
        "error",
        "data",
        "item",
        "value",
        "result",
    }
)


def extract_changed_symbols(worktree: Path, base_sha: str, head_sha: str, prod_files: list[str]) -> list[str]:
    symbols: set[str] = set()
    for f in prod_files:
        stem = Path(f).stem
        if len(stem) >= 3 and stem.lower() not in IGNORE_SYMBOLS:
            symbols.add(stem)
        for line in diff_patch_lines(worktree, base_sha, head_sha, f):
            for pat in SYMBOL_PATTERNS:
                for m in pat.finditer(line):
                    sym = m.group(1)
                    if len(sym) >= 3 and sym.lower() not in IGNORE_SYMBOLS:
                        symbols.add(sym)
    return sorted(symbols)


def _search_files_containing(worktree: Path, pkg_rel: str, symbols: list[str]) -> list[str]:
    if not symbols:
        return []
    pattern = "|".join(re.escape(s) for s in symbols[:40])
    search_root = worktree if pkg_rel in ("", ".") else (worktree / pkg_rel)
    if not search_root.exists():
        return []

    rg = shutil.which("rg")
    if rg:
        proc = subprocess.run(
            [rg, "-l", "--no-messages", "-e", pattern, str(search_root)],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        raw_lines = proc.stdout.splitlines() if proc.returncode in (0, 1) else []
        out: list[str] = []
        for p in raw_lines:
            try:
                rel = Path(p).resolve().relative_to(worktree.resolve()).as_posix()
                out.append(rel)
            except ValueError:
                continue
        return sorted(set(out))

    args = ["grep", "-l", "-E", pattern]
    if pkg_rel not in ("", "."):
        args.extend(["--", pkg_rel])
    res = run_git(worktree, *args, timeout=30)
    return sorted({line.strip() for line in res.stdout.splitlines() if line.strip()}) if res.code == 0 else []


def discover_related_tests(
    worktree: Path,
    base_sha: str,
    head_sha: str,
    cfg: FixctlConfig,
) -> dict[str, dict[str, Any]]:
    """Discover related test files per affected package (Ring 1 diff + Ring 2 symbol refs)."""
    files = changed_files(worktree, base_sha, head_sha)
    by_pkg: dict[str, list[str]] = {}
    for f in files:
        pkg = cfg.package_for_file(f)
        by_pkg.setdefault(pkg.name, []).append(f)

    discovered: dict[str, dict[str, Any]] = {}
    max_tests = cfg.governance.related_tests_max

    for pkg in cfg.packages:
        pkg_files = by_pkg.get(pkg.name, [])
        if not pkg_files:
            continue
        ring1 = sorted([f for f in pkg_files if is_test_file(f, pkg.test_globs)])
        prod = sorted([f for f in pkg_files if is_production_file(f, pkg.test_globs)])
        symbols = extract_changed_symbols(worktree, base_sha, head_sha, prod)
        refs = _search_files_containing(worktree, pkg.path, symbols)
        ring2 = sorted([f for f in refs if is_test_file(f, pkg.test_globs) and f not in ring1])

        selected = (ring1 + ring2)[:max_tests]
        not_run = (ring1 + ring2)[max_tests:]
        discovered[pkg.name] = {
            "package": pkg.name,
            "path": pkg.path,
            "ring1": ring1,
            "ring2": ring2,
            "prod_files": prod,
            "symbols": symbols[:25],
            "selected": selected,
            "not_run": not_run,
            "native_cmd": pkg.related_cmd,
        }
    return discovered


def _run_pkg_command(cmd: str, cwd: Path, timeout: float) -> tuple[int, str]:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout + ("\n" + proc.stderr if proc.stderr else "")
    except subprocess.TimeoutExpired:
        return 124, f"command timed out after {timeout}s"


def _rel_to_pkg(files: list[str], pkg: PackageConfig) -> list[str]:
    """Convert repo-root-relative paths into paths relative to `pkg.path`."""
    prefix = pkg.path.replace("\\", "/").strip("/")
    if prefix in ("", "."):
        return list(files)
    out: list[str] = []
    for f in files:
        norm = f.replace("\\", "/")
        if norm.startswith(prefix + "/"):
            out.append(norm[len(prefix) + 1 :])
        else:
            out.append(norm)
    return out


def _substitute_cmd(
    template: str, worktree: Path, pkg: PackageConfig, files: list[str], junit_file: Path
) -> str:
    """Safe placeholder substitution (does not fail on literal `{}` in shell commands)."""
    pkg_files = _rel_to_pkg(files, pkg)
    quoted_files = " ".join(shlex.quote(f) for f in pkg_files)
    replacements = {
        "{worktree}": shlex.quote(str(worktree)),
        "{package_dir}": shlex.quote(str(pkg.resolve_path(worktree))),
        "{files}": quoted_files,
        "{junit}": shlex.quote(str(junit_file)),
    }
    cmd = template
    for k, v in replacements.items():
        cmd = cmd.replace(k, v)
    return cmd


def run_related_tests(
    repo_root: Path,
    worktree: Path,
    base_sha: str,
    head_sha: str,
    cfg: FixctlConfig,
) -> dict[str, Any]:
    """Run discovered related tests on `head`, and re-run failing ones on `base` to isolate regressions."""
    plan = discover_related_tests(worktree, base_sha, head_sha, cfg)
    pkg_map = {p.name: p for p in cfg.packages}
    results: dict[str, Any] = {}
    new_failures: list[str] = []
    preexisting_failures: list[str] = []
    not_verified: list[str] = []

    for pkg_name, entry in plan.items():
        pkg = pkg_map[pkg_name]
        selected: list[str] = entry["selected"]
        prod_files: list[str] = entry["prod_files"]
        if entry["not_run"]:
            not_verified.append(f"{pkg_name}: {len(entry['not_run'])} related test file(s) skipped by cap")

        # Vitest `related` and Jest `--findRelatedTests` expect source files when no test files were selected
        uses_source_finder = bool(
            pkg.related_cmd
            and ("vitest related" in pkg.related_cmd or "--findRelatedTests" in pkg.related_cmd)
        )
        target_files = (prod_files + selected) if uses_source_finder else selected

        cmd_template = pkg.related_cmd or pkg.test_cmd
        if not cmd_template:
            results[pkg_name] = {**entry, "status": "not_configured"}
            not_verified.append(f"{pkg_name}: no test_cmd/related_cmd configured")
            continue

        if "{files}" in cmd_template and not target_files:
            # Fall back to package test_cmd if available, else report no related tests cleanly
            if pkg.test_cmd and "{files}" not in pkg.test_cmd:
                cmd_template = pkg.test_cmd
            else:
                results[pkg_name] = {
                    **entry,
                    "status": "no_related_tests",
                    "head": {"passed": 0, "failed": 0},
                }
                continue

        with tempfile.TemporaryDirectory(prefix="fixctl-rel-") as td:
            junit_head = Path(td) / "head-junit.xml"
            cmd_head = _substitute_cmd(cmd_template, worktree, pkg, target_files, junit_head)
            pkg_cwd = worktree if pkg.path in ("", ".") else (worktree / pkg.path)
            code_h, out_h = _run_pkg_command(cmd_head, pkg_cwd, timeout=cfg.verifier.timeout_seconds)
            junit_target = (
                (pkg_cwd / pkg.junit_path) if pkg.junit_path and not junit_head.is_file() else junit_head
            )
            suite_h = parse_test_output(code_h, out_h, junit_target if junit_target.exists() else None)

            pkg_res: dict[str, Any] = {
                **entry,
                "command": cmd_head,
                "head_exit": code_h,
                "head": suite_h.to_dict(),
                "status": "pass" if code_h == 0 and suite_h.failed == 0 and suite_h.errors == 0 else "fail",
            }

            if pkg_res["status"] == "fail":
                base_wt = Path(td) / "base-wt"
                added = run_git(repo_root, "worktree", "add", "--detach", str(base_wt), base_sha)
                try:
                    if added.code == 0:
                        existing_on_base = [f for f in target_files if (base_wt / f).exists()]
                        if "{files}" in cmd_template and not existing_on_base:
                            # Every failing target file is newly added on head -> unequivocally a new failure!
                            for name in suite_h.failed_names() or [f"exit {code_h}"]:
                                new_failures.append(f"{pkg_name}:{name}")
                        else:
                            junit_base = Path(td) / "base-junit.xml"
                            base_pkg_cwd = base_wt if pkg.path in ("", ".") else (base_wt / pkg.path)
                            cmd_base = _substitute_cmd(
                                cmd_template, base_wt, pkg, existing_on_base, junit_base
                            )
                            code_b, out_b = _run_pkg_command(
                                cmd_base, base_pkg_cwd, timeout=cfg.verifier.timeout_seconds
                            )
                            base_junit_target = (
                                (base_pkg_cwd / pkg.junit_path)
                                if pkg.junit_path and not junit_base.is_file()
                                else junit_base
                            )
                            suite_b = parse_test_output(
                                code_b, out_b, base_junit_target if base_junit_target.exists() else None
                            )
                            pkg_res["base_exit"] = code_b
                            pkg_res["base"] = suite_b.to_dict()

                            head_failed = set(suite_h.failed_names())
                            base_failed = set(suite_b.failed_names())
                            if not head_failed and code_h != 0:
                                if code_b == 0:
                                    new_failures.append(
                                        f"{pkg_name}: suite exited {code_h} on head (passed on base)"
                                    )
                                else:
                                    preexisting_failures.append(
                                        f"{pkg_name}: suite failed on both base and head"
                                    )
                            else:
                                for name in sorted(head_failed - base_failed):
                                    new_failures.append(f"{pkg_name}:{name}")
                                for name in sorted(head_failed & base_failed):
                                    preexisting_failures.append(f"{pkg_name}:{name}")
                    else:
                        new_failures.append(f"{pkg_name}: head failed and base worktree could not be created")
                finally:
                    run_git(repo_root, "worktree", "remove", "--force", str(base_wt))

            results[pkg_name] = pkg_res

    return {
        "base_sha": base_sha,
        "head_sha": head_sha,
        "packages": results,
        "new_failures": new_failures,
        "preexisting_failures": preexisting_failures,
        "not_verified": not_verified,
        "passed": len(new_failures) == 0,
    }
