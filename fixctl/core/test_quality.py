"""Deterministic test quality auditor: base fast-fail/deadlock, global leak, and hunk-level mutation checks."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig, PackageConfig
from fixctl.core.git_ops import (
    changed_files,
    is_production_file,
    is_test_file,
    run_git,
    run_worktree_setup,
)
from fixctl.core.state import TicketState, TicketStore, utc_now

HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

JS_LEAK_GUARD_SOURCE = """\
const _baselineGlobals = new Set(Object.keys(globalThis));
const _unhandled = [];
process.on("unhandledRejection", (reason) => {
  _unhandled.push(String(reason && reason.message ? reason.message : reason));
});
process.on("exit", () => {
  const leaked = Object.keys(globalThis).filter((k) => !_baselineGlobals.has(k));
  if (leaked.length || _unhandled.length) {
    process.stderr.write(
      "\\nFIXCTL_LEAK_GUARD:" + JSON.stringify({ leaked_globals: leaked, unhandled_rejections: _unhandled }) + "\\n"
    );
    if (process.exitCode === 0 || process.exitCode === undefined) {
      process.exitCode = 1;
    }
  }
});
"""


@dataclass(frozen=True)
class ProdHunk:
    file: str
    start_line: int
    end_line: int
    patch_text: str


def extract_prod_hunks(
    worktree: Path,
    base_sha: str,
    head_sha: str,
    prod_files: list[str],
    *,
    max_hunks: int = 12,
) -> list[ProdHunk]:
    """Parse individual unified diff hunks for `prod_files` so each can be reverse-applied independently."""
    hunks: list[ProdHunk] = []
    for rel in prod_files:
        res = run_git(
            worktree, "diff", "--no-renames", "--no-color", "-U3", f"{base_sha}..{head_sha}", "--", rel
        )
        if res.code != 0 or not res.stdout.strip():
            continue
        lines = res.stdout.splitlines(keepends=True)
        header_lines: list[str] = []
        idx = 0
        while idx < len(lines) and not lines[idx].startswith("@@ "):
            header_lines.append(lines[idx])
            idx += 1
        while idx < len(lines):
            if not lines[idx].startswith("@@ "):
                idx += 1
                continue
            m = HUNK_HEADER_RE.match(lines[idx])
            hunk_start = idx
            idx += 1
            while idx < len(lines) and not lines[idx].startswith("@@ "):
                idx += 1
            hunk_body = lines[hunk_start:idx]
            start_line = int(m.group(3)) if m else 1
            count = int(m.group(4)) if (m and m.group(4) is not None) else 1
            end_line = start_line + max(count, 1) - 1
            patch_text = "".join(header_lines) + "".join(hunk_body)
            hunks.append(ProdHunk(file=rel, start_line=start_line, end_line=end_line, patch_text=patch_text))
            if len(hunks) >= max_hunks:
                return hunks
    return hunks


def _run_cmd(cmd: str, cwd: Path, timeout: float) -> tuple[int, str]:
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
        out = (proc.stdout + ("\n" + proc.stderr if proc.stderr else "")).strip()
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"


def _build_test_command(
    pkg: PackageConfig,
    wt: Path,
    rel_test_files: list[str],
    timeout_seconds: int,
    *,
    leak_guard_path: Path | None = None,
) -> tuple[str, Path]:
    pkg_cwd = wt if pkg.path in ("", ".") else (wt / pkg.path)
    pkg_prefix = "" if pkg.path in ("", ".") else pkg.path.strip("/") + "/"
    local_files = [
        f[len(pkg_prefix) :] if pkg_prefix and f.startswith(pkg_prefix) else f for f in rel_test_files
    ]
    quoted = " ".join(shlex.quote(f) for f in local_files)

    if local_files and all(f.endswith((".mjs", ".cjs", ".js")) for f in local_files) and shutil.which("node"):
        guard_flag = f"--import {shlex.quote(leak_guard_path.as_uri())} " if leak_guard_path else ""
        timeout_ms = max(1000, int(timeout_seconds * 1000))
        return f"node {guard_flag}--test-timeout={timeout_ms} --test {quoted}", pkg_cwd

    if local_files and all(f.endswith(".py") for f in local_files):
        return f"{shlex.quote(sys.executable)} -m pytest -q {quoted}", pkg_cwd

    template = pkg.related_cmd or pkg.test_cmd
    if template:
        if "{files}" in template:
            return template.replace("{files}", quoted), pkg_cwd
        return template, pkg_cwd

    return f"{shlex.quote(sys.executable)} -m pytest -q {quoted}", pkg_cwd


def _parse_leak_guard(output: str) -> tuple[list[str], list[str]]:
    leaked: list[str] = []
    unhandled: list[str] = []
    for line in output.splitlines():
        if line.startswith("FIXCTL_LEAK_GUARD:"):
            try:
                data = json.loads(line.split(":", 1)[1])
            except ValueError:
                continue
            if isinstance(data, dict):
                leaked.extend(str(x) for x in data.get("leaked_globals", []))
                unhandled.extend(str(x) for x in data.get("unhandled_rejections", []))
    return sorted(set(leaked)), sorted(set(unhandled))


def _group_tests_by_pkg(test_files: list[str], cfg: FixctlConfig) -> list[tuple[PackageConfig, list[str]]]:
    groups: dict[str, tuple[PackageConfig, list[str]]] = {}
    for rel in test_files:
        pkg = cfg.package_for_file(rel)
        if pkg.name not in groups:
            groups[pkg.name] = (pkg, [])
        groups[pkg.name][1].append(rel)
    return list(groups.values())


def run_test_quality(
    store: TicketStore,
    state: TicketState,
    cfg: FixctlConfig,
    *,
    run_mutation: bool | None = None,
    timeout_seconds: int | None = None,
    max_hunks: int = 12,
) -> dict[str, Any]:
    """Run deterministic test quality gates on changed test files:
    1. Head execution + JS globalThis leak / unhandledRejection detection.
    2. Base fast-fail check (catches deadlocks and base-pass tautologies with 0 tokens).
    3. Hunk-level mutation verification (reverts each prod hunk individually to prove tests catch it).
    """
    wt = Path(state.worktree)
    base_sha = state.base_sha
    head_sha = state.head_sha
    timeout = float(
        timeout_seconds if timeout_seconds is not None else cfg.governance.verify_tests_timeout_seconds
    )
    do_mutation = cfg.governance.verify_tests_mutation if run_mutation is None else run_mutation

    all_changed = (
        changed_files(wt, base_sha, head_sha) if (base_sha and head_sha and head_sha != base_sha) else []
    )
    prod_files: list[str] = []
    test_files: list[str] = []
    for rel in all_changed:
        pkg = cfg.package_for_file(rel)
        if is_test_file(rel, pkg.test_globs):
            if (wt / rel).is_file():
                test_files.append(rel)
        elif is_production_file(rel, pkg.test_globs):
            prod_files.append(rel)

    findings: list[dict[str, Any]] = []
    if not test_files:
        report: dict[str, Any] = {
            "ticket": state.ticket,
            "base_sha": base_sha,
            "head_sha": head_sha,
            "at": utc_now(),
            "passed": False,
            "prod_files": prod_files,
            "test_files": [],
            "head": {"passed": False, "leaked_globals": [], "unhandled_rejections": []},
            "base": {"failed_fast": False, "deadlocked": False, "tautology": False},
            "mutation": {"ran": False, "total_hunks": 0, "killed": 0, "survived": []},
            "findings": [
                {
                    "code": "NO_TEST_FILES_CHANGED",
                    "severity": "medium",
                    "detail": "No test files were added or modified in base..head.",
                }
            ],
        }
        store.write_json("test-quality.json", report)
        return report

    groups = _group_tests_by_pkg(test_files, cfg)
    head_ok = True
    all_leaked: list[str] = []
    all_unhandled: list[str] = []
    head_tails: list[str] = []

    with tempfile.TemporaryDirectory(prefix="fixctl-testq-") as td:
        tmp = Path(td)
        leak_guard = tmp / "leak-guard.mjs"
        leak_guard.write_text(JS_LEAK_GUARD_SOURCE, encoding="utf-8")

        # 1. Head run with global leak & unhandledRejection guard
        for pkg, files in groups:
            cmd, pkg_cwd = _build_test_command(pkg, wt, files, int(timeout), leak_guard_path=leak_guard)
            code, out = _run_cmd(cmd, pkg_cwd, timeout=timeout + 5.0)
            leaked, unhandled = _parse_leak_guard(out)
            all_leaked.extend(leaked)
            all_unhandled.extend(unhandled)
            if code != 0:
                head_ok = False
                head_tails.append(out[-500:])

        all_leaked = sorted(set(all_leaked))
        all_unhandled = sorted(set(all_unhandled))
        if all_leaked:
            findings.append(
                {
                    "code": "GLOBAL_LEAK",
                    "severity": "medium",
                    "detail": f"Test(s) leaked globalThis keys: {', '.join(all_leaked[:10])}",
                }
            )
        if all_unhandled:
            findings.append(
                {
                    "code": "UNHANDLED_REJECTION",
                    "severity": "high",
                    "detail": f"Test(s) emitted unhandled rejection(s): {'; '.join(all_unhandled[:5])}",
                }
            )
        if not head_ok and not all_leaked and not all_unhandled:
            findings.append(
                {
                    "code": "HEAD_TESTS_FAILED",
                    "severity": "high",
                    "detail": "Changed test file(s) failed on head.",
                }
            )

        # 2. Base fast-fail / deadlock / tautology check
        base_deadlocked = False
        base_tautology = False
        base_failed_fast = False
        base_wt = tmp / "base-wt"
        added_base = run_git(cfg.repo_root, "worktree", "add", "--detach", str(base_wt), base_sha)
        if added_base.code == 0:
            try:
                if cfg.worktree_setup_cmd:
                    run_worktree_setup(base_wt, cfg.repo_root, cfg.worktree_setup_cmd)
                for rel in test_files:
                    dst = base_wt / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes((wt / rel).read_bytes())

                any_failed = False
                for pkg, files in groups:
                    cmd, pkg_cwd = _build_test_command(pkg, base_wt, files, int(timeout))
                    code, _ = _run_cmd(cmd, pkg_cwd, timeout=timeout + 2.0)
                    if code == 124:
                        base_deadlocked = True
                        findings.append(
                            {
                                "code": "DEADLOCK_ON_BASE",
                                "severity": "medium",
                                "detail": (
                                    f"Changed test(s) in {pkg.name} timed out after {int(timeout)}s on base "
                                    "(use bounded assertion/race instead of unbounded await)."
                                ),
                            }
                        )
                    elif code != 0:
                        any_failed = True
                if not base_deadlocked:
                    if any_failed:
                        base_failed_fast = True
                    else:
                        base_tautology = True
                        findings.append(
                            {
                                "code": "TAUTOLOGY_ON_BASE",
                                "severity": "high",
                                "detail": "All changed test files passed on unfixed base (defect not exercised).",
                            }
                        )
            finally:
                run_git(cfg.repo_root, "worktree", "remove", "--force", str(base_wt))

        # 3. Hunk-level mutation verification on detached head worktree
        mut_ran = False
        killed = 0
        survived: list[dict[str, Any]] = []
        skipped_hunks = 0
        hunks = (
            extract_prod_hunks(wt, base_sha, head_sha, prod_files, max_hunks=max_hunks) if do_mutation else []
        )
        if do_mutation and hunks and head_ok:
            mut_wt = tmp / "mut-wt"
            added_mut = run_git(cfg.repo_root, "worktree", "add", "--detach", str(mut_wt), head_sha)
            if added_mut.code == 0:
                mut_ran = True
                try:
                    if cfg.worktree_setup_cmd:
                        run_worktree_setup(mut_wt, cfg.repo_root, cfg.worktree_setup_cmd)
                    for idx, hunk in enumerate(hunks):
                        patch_file = tmp / f"hunk-{idx}.patch"
                        patch_file.write_text(hunk.patch_text, encoding="utf-8")
                        applied = run_git(mut_wt, "apply", "-R", "--recount", str(patch_file))
                        if applied.code != 0:
                            skipped_hunks += 1
                            continue
                        try:
                            hunk_killed = False
                            for pkg, files in groups:
                                cmd, pkg_cwd = _build_test_command(pkg, mut_wt, files, int(timeout))
                                code, _ = _run_cmd(cmd, pkg_cwd, timeout=timeout + 2.0)
                                if code != 0:
                                    hunk_killed = True
                                    break
                            if hunk_killed:
                                killed += 1
                            else:
                                entry = {
                                    "file": hunk.file,
                                    "start_line": hunk.start_line,
                                    "end_line": hunk.end_line,
                                }
                                survived.append(entry)
                                findings.append(
                                    {
                                        "code": "SURVIVED_MUTANT",
                                        "severity": "medium",
                                        "detail": (
                                            f"Reverting prod hunk {hunk.file}:{hunk.start_line}-{hunk.end_line} "
                                            "still passed all changed tests (weak test or dead code)."
                                        ),
                                    }
                                )
                        finally:
                            run_git(mut_wt, "checkout", "--", hunk.file)
                finally:
                    run_git(cfg.repo_root, "worktree", "remove", "--force", str(mut_wt))

    passed = head_ok and not findings
    report = {
        "ticket": state.ticket,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "at": utc_now(),
        "passed": passed,
        "prod_files": prod_files,
        "test_files": test_files,
        "head": {
            "passed": head_ok,
            "leaked_globals": all_leaked,
            "unhandled_rejections": all_unhandled,
            "error_tail": "\n".join(head_tails)[-800:],
        },
        "base": {
            "failed_fast": base_failed_fast,
            "deadlocked": base_deadlocked,
            "tautology": base_tautology,
        },
        "mutation": {
            "ran": mut_ran,
            "total_hunks": len(hunks),
            "killed": killed,
            "survived": survived,
            "skipped": skipped_hunks,
        },
        "findings": findings,
    }
    store.write_json("test-quality.json", report)
    return report
