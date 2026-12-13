"""Deterministic test quality auditor: base fast-fail/deadlock, global leak, and hunk-level mutation checks."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import time
import tokenize
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

from fixctl.adapters.verifier import _run_shell
from fixctl.core.config import FixctlConfig, PackageConfig
from fixctl.core.git_ops import (
    changed_files,
    current_head,
    is_dirty,
    is_production_file,
    is_test_file,
    run_git,
    run_worktree_setup,
)
from fixctl.core.state import TicketState, TicketStore, utc_now

HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
SYNTAX_ERR_RE = re.compile(
    r"(?:SyntaxError|IndentationError|ParseError|error\[E\d+\]|cannot compile|"
    r"expected .*, found|TS\d{4}:|syntax error:|error CS\d{4}:|error: .*expected)"
)

C_FAMILY_EXTS = frozenset({".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".c", ".cc", ".cpp", ".cs", ".swift"})
PYTHON_EXTS = frozenset({".py"})

# Token-safe micro-mutation swaps (deliberately excludes `<`/`>` to avoid generic/JSX syntax breakage)
C_FAMILY_SWAPS: tuple[tuple[str, str, str], ...] = (
    ("&&", "||", "and_to_or"),
    ("||", "&&", "or_to_and"),
    ("===", "!==", "strict_eq_flip"),
    ("!==", "===", "strict_neq_flip"),
    ("==", "!=", "eq_flip"),
    ("!=", "==", "neq_flip"),
    ("true", "false", "bool_true_to_false"),
    ("false", "true", "bool_false_to_true"),
)
PYTHON_SWAPS: tuple[tuple[str, str, str], ...] = (
    (" and ", " or ", "and_to_or"),
    (" or ", " and ", "or_to_and"),
    (" is not ", " is ", "is_not_flip"),
    (" is ", " is not ", "is_flip"),
    ("==", "!=", "eq_flip"),
    ("!=", "==", "neq_flip"),
    ("True", "False", "bool_true_to_false"),
    ("False", "True", "bool_false_to_true"),
)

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


@dataclass(frozen=True)
class MicroMutant:
    file: str
    line: int
    kind: str
    original: str
    mutated: str


def _is_skippable_code_line(stripped: str) -> bool:
    if not stripped:
        return True
    if stripped.startswith(("//", "#", "/*", "*", "*/", "import ", "from ", "export ", "package ", "use ", "@")):
        return True
    return stripped.startswith(("<", '"', "'", "`"))


def _multiline_non_code_lines(file_path: Path, *, is_python: bool) -> set[int]:
    """Return 1-based line numbers inside multiline docstrings (Python) or `/* ... */` block comments (C-family)."""
    if not file_path.is_file():
        return set()
    try:
        src = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()

    non_code: set[int] = set()
    if is_python:
        try:
            for tok in tokenize.generate_tokens(StringIO(src).readline):
                if tok.type == tokenize.STRING:
                    start_line, start_col = tok.start
                    end_line, _ = tok.end
                    if end_line > start_line:
                        for ln in range(start_line + 1, end_line + 1):
                            non_code.add(ln)
                        if not tok.line[:start_col].strip():
                            non_code.add(start_line)
                    elif not tok.line[:start_col].strip():
                        non_code.add(start_line)
        except (tokenize.TokenError, IndentationError):
            pass
        return non_code

    in_block = False
    for lineno, line in enumerate(src.splitlines(), start=1):
        i = 0
        n = len(line)
        in_quote = ""
        escaped = False
        if in_block:
            non_code.add(lineno)
        while i < n:
            ch = line[i]
            if in_block:
                if ch == "*" and i + 1 < n and line[i + 1] == "/":
                    in_block = False
                    i += 2
                    continue
                i += 1
                continue
            if escaped:
                escaped = False
                i += 1
                continue
            if in_quote:
                if ch == "\\":
                    escaped = True
                elif ch == in_quote:
                    in_quote = ""
                i += 1
                continue
            if ch in ('"', "'", "`"):
                in_quote = ch
                i += 1
                continue
            if ch == "/" and i + 1 < n and line[i + 1] == "/":
                break
            if ch == "/" and i + 1 < n and line[i + 1] == "*":
                in_block = True
                i += 2
                continue
            i += 1
    return non_code


def _replace_outside_strings(line: str, old: str, new: str, *, comment_prefix: str = "//") -> str | None:
    """Replace the first occurrence of `old` in `line` outside quotes and language-appropriate comments."""
    in_quote = ""
    escaped = False
    i = 0
    n = len(line)
    old_len = len(old)
    is_word_tok = old.isalpha()
    while i < n:
        ch = line[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if in_quote:
            if ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = ""
            i += 1
            continue
        if ch in ('"', "'", "`"):
            in_quote = ch
            i += 1
            continue
        if comment_prefix == "#" and ch == "#":
            break
        if comment_prefix == "//" and ch == "/" and i + 1 < n:
            nxt = line[i + 1]
            if nxt == "/":
                break
            if nxt == "*":
                end_idx = line.find("*/", i + 2)
                if end_idx == -1:
                    break
                i = end_idx + 2
                continue
        if line[i : i + old_len] == old:
            if old in ("==", "!=") and (
                (i > 0 and line[i - 1] in ("=", "!")) or (i + old_len < n and line[i + old_len] == "=")
            ):
                i += 1
                continue
            if is_word_tok:
                prev_ok = i == 0 or not (line[i - 1].isalnum() or line[i - 1] == "_")
                next_ok = i + old_len >= n or not (line[i + old_len].isalnum() or line[i + old_len] == "_")
                if not (prev_ok and next_ok):
                    i += 1
                    continue
            return line[:i] + new + line[i + old_len :]
        i += 1
    return None


def generate_micro_mutants(
    worktree: Path,
    base_sha: str,
    head_sha: str,
    prod_files: list[str],
    *,
    max_mutants: int = 8,
) -> list[MicroMutant]:
    """Generate syntax-safe, language-aware micro-mutants on added/modified production lines only."""
    if max_mutants <= 0:
        return []
    mutants: list[MicroMutant] = []
    for rel in prod_files:
        ext = Path(rel).suffix.lower()
        is_py = ext in PYTHON_EXTS
        swaps = PYTHON_SWAPS if is_py else (C_FAMILY_SWAPS if ext in C_FAMILY_EXTS else ())
        if not swaps:
            continue
        comment_prefix = "#" if is_py else "//"
        res = run_git(worktree, "diff", "--no-renames", "--no-color", "-U0", f"{base_sha}..{head_sha}", "--", rel)
        if res.code != 0 or not res.stdout.strip():
            continue
        non_code_lines = _multiline_non_code_lines(worktree / rel, is_python=is_py)
        cur_line = 0
        for raw in res.stdout.splitlines():
            hm = HUNK_HEADER_RE.match(raw)
            if hm:
                cur_line = int(hm.group(3))
                continue
            if raw.startswith("+") and not raw.startswith("+++"):
                code_line = raw[1:]
                stripped = code_line.strip()
                if cur_line not in non_code_lines and not _is_skippable_code_line(stripped):
                    for old, new, kind in swaps:
                        mutated = _replace_outside_strings(code_line, old, new, comment_prefix=comment_prefix)
                        if mutated is not None and mutated != code_line:
                            mutants.append(
                                MicroMutant(
                                    file=rel,
                                    line=cur_line,
                                    kind=kind,
                                    original=code_line,
                                    mutated=mutated,
                                )
                            )
                            break
                cur_line += 1
                if len(mutants) >= max_mutants:
                    return mutants
    return mutants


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
    return _run_shell(cmd, cwd, env, timeout)


def _substitute_placeholders(
    template: str,
    wt: Path,
    pkg_cwd: Path,
    quoted_files: str,
    junit_path: Path | None,
) -> str:
    cmd = template.replace("{files}", quoted_files)
    cmd = cmd.replace("{package_dir}", shlex.quote(str(pkg_cwd)))
    cmd = cmd.replace("{worktree}", shlex.quote(str(wt)))
    if "{junit}" in cmd:
        target = junit_path if junit_path is not None else (Path(tempfile.gettempdir()) / "fixctl-tq-junit.xml")
        cmd = cmd.replace("{junit}", shlex.quote(str(target)))
    return cmd


def _go_pkg_targets(local_files: list[str]) -> str:
    dirs = sorted(
        {
            f"./{Path(f).parent.as_posix()}" if Path(f).parent != Path(".") else "."
            for f in local_files
        }
    )
    return " ".join(shlex.quote(d) for d in dirs) if dirs else "."


def _build_test_command(
    pkg: PackageConfig,
    wt: Path,
    rel_test_files: list[str],
    timeout_seconds: int,
    *,
    leak_guard_path: Path | None = None,
    junit_path: Path | None = None,
    hygiene: bool = False,
) -> tuple[str, Path]:
    pkg_cwd = wt if pkg.path in ("", ".") else (wt / pkg.path)
    pkg_prefix = "" if pkg.path in ("", ".") else pkg.path.strip("/") + "/"
    local_files = [
        f[len(pkg_prefix) :] if pkg_prefix and f.startswith(pkg_prefix) else f for f in rel_test_files
    ]
    quoted = " ".join(shlex.quote(f) for f in local_files)
    template = pkg.related_cmd or pkg.test_cmd

    # 1. Honor explicit configured runners first (Vitest, Jest, Cargo, Maven, Gradle, custom commands).
    if template:
        stripped_tpl = template.strip()
        is_node_native = stripped_tpl.startswith("node ") and "--test" in stripped_tpl
        is_bare_pytest = stripped_tpl.startswith("pytest ") or stripped_tpl == "pytest"
        is_go_all = stripped_tpl.startswith("go test ") and "./..." in stripped_tpl

        if is_node_native and local_files and shutil.which("node"):
            guard_flag = f"--import {shlex.quote(leak_guard_path.as_uri())} " if leak_guard_path else ""
            timeout_ms = max(1000, int(timeout_seconds * 1000))
            return f"node {guard_flag}--test-timeout={timeout_ms} --test {quoted}", pkg_cwd

        if is_go_all and local_files and all(f.endswith("_test.go") for f in local_files) and shutil.which("go"):
            cgo_ok = os.environ.get("CGO_ENABLED", "") != "0"
            race_flag = "-race " if (hygiene and cgo_ok) else ""
            return f"go test {race_flag}-timeout {int(timeout_seconds)}s {_go_pkg_targets(local_files)}", pkg_cwd

        if is_bare_pytest and local_files and all(f.endswith(".py") for f in local_files):
            rewritten = f"{shlex.quote(sys.executable)} -m pytest" + stripped_tpl[len("pytest") :]
            return _substitute_placeholders(rewritten, wt, pkg_cwd, quoted, junit_path), pkg_cwd

        return _substitute_placeholders(template, wt, pkg_cwd, quoted, junit_path), pkg_cwd

    # 2. Fallback auto-runners when neither related_cmd nor test_cmd is configured.
    if local_files and all(f.endswith((".mjs", ".cjs", ".js")) for f in local_files) and shutil.which("node"):
        guard_flag = f"--import {shlex.quote(leak_guard_path.as_uri())} " if leak_guard_path else ""
        timeout_ms = max(1000, int(timeout_seconds * 1000))
        return f"node {guard_flag}--test-timeout={timeout_ms} --test {quoted}", pkg_cwd

    if local_files and all(f.endswith(".py") for f in local_files):
        return f"{shlex.quote(sys.executable)} -m pytest -q {quoted}", pkg_cwd

    if local_files and all(f.endswith("_test.go") for f in local_files) and shutil.which("go"):
        cgo_ok = os.environ.get("CGO_ENABLED", "") != "0"
        race_flag = "-race " if (hygiene and cgo_ok) else ""
        return f"go test {race_flag}-timeout {int(timeout_seconds)}s {_go_pkg_targets(local_files)}", pkg_cwd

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


def _test_batches(
    tests: list[str], cfg: FixctlConfig, override: int | None
) -> list[tuple[PackageConfig, list[str], int]]:
    """Split only file-selectable runners. Every batch runs on both clean sides."""
    fast = override or cfg.governance.verify_tests_timeout_seconds
    slow = override or cfg.governance.slow_test_timeout_seconds
    first, last = [], []
    for pkg, files in _group_tests_by_pkg(tests, cfg):
        delayed = [f for f in files if any(fnmatch.fnmatchcase(f, g) for g in cfg.governance.slow_test_globs)]
        template = pkg.related_cmd or pkg.test_cmd
        node = template.strip().startswith("node ") and "--test" in template and shutil.which("node")
        if delayed and template and "{files}" not in template and not node:
            delayed = files
        quick = [f for f in files if f not in delayed]
        if quick:
            first.append((pkg, quick, fast))
        if delayed:
            last.append((pkg, delayed, slow))
    return first + last


def _unavailable(code: int, out: str) -> bool:
    return (
        code < 0
        or code >= 124
        or (code != 0 and re.search(r"test timed out after \d+ms|^ℹ cancelled [1-9]", out, re.M) is not None)
        or "failureType: 'testTimeoutFailure'" in out
    )


def quality_blocked(report: dict[str, Any]) -> bool:
    """Only coverage signals need reviewer judgment. Execution failures always block."""
    findings = report.get("findings")
    if not isinstance(findings, list):
        return True
    if not findings:
        return report.get("passed") is not True
    for finding in findings:
        if not isinstance(finding, dict) or finding.get("severity") != "medium":
            return True
        if finding.get("code") == "NO_TEST_FILES_CHANGED" and report.get("test_files") == []:
            continue
        if finding.get("code") == "SURVIVED_MUTANT" and (report.get("head") or {}).get("passed") is True:
            continue
        return True
    return False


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
    if timeout_seconds is not None and timeout_seconds <= 0:
        raise ValueError("Test timeout must be positive")
    receipt = (
        "test-quality-preview.json"
        if run_mutation is False and cfg.governance.verify_tests_mutation
        else "test-quality.json"
    )
    # A setup or worktree failure must not leave an old successful result in its place.
    store.path(receipt).unlink(missing_ok=True)
    if receipt == "test-quality.json" and (current_head(wt) != head_sha or is_dirty(wt)):
        raise ValueError("Commit changes before running verify-tests on the ticket head")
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
        store.write_json(receipt, report)
        return report

    groups = _test_batches(test_files, cfg, timeout_seconds)
    head_ok = True
    all_leaked: list[str] = []
    all_unhandled: list[str] = []
    head_tails: list[str] = []

    with tempfile.TemporaryDirectory(prefix="fixctl-testq-") as td:
        tmp = Path(td)
        leak_guard = tmp / "leak-guard.mjs"
        leak_guard.write_text(JS_LEAK_GUARD_SOURCE, encoding="utf-8")

        # 1. Head run with JS leak guard + optional custom per-package hygiene_cmd
        hygiene_failures: list[str] = []
        for idx, (pkg, files, timeout) in enumerate(groups):
            junit_file = tmp / f"head-{idx}-junit.xml"
            cmd, pkg_cwd = _build_test_command(
                pkg,
                wt,
                files,
                int(timeout),
                leak_guard_path=leak_guard,
                junit_path=junit_file,
                hygiene=False,
            )
            code, out = _run_cmd(cmd, pkg_cwd, timeout=timeout + 5.0)
            leaked, unhandled = _parse_leak_guard(out)
            all_leaked.extend(leaked)
            all_unhandled.extend(unhandled)
            if code != 0:
                head_ok = False
                head_tails.append(out[-500:])
            if pkg.hygiene_cmd:
                pkg_prefix = "" if pkg.path in ("", ".") else pkg.path.strip("/") + "/"
                local_files = [
                    f[len(pkg_prefix) :] if pkg_prefix and f.startswith(pkg_prefix) else f for f in files
                ]
                quoted_files = " ".join(shlex.quote(f) for f in local_files)
                h_cmd = _substitute_placeholders(
                    pkg.hygiene_cmd, wt, pkg_cwd, quoted_files, tmp / f"hygiene-{idx}-junit.xml"
                )
                h_code, h_out = _run_cmd(h_cmd, pkg_cwd, timeout=timeout + 5.0)
                if h_code != 0:
                    hygiene_failures.append(f"{pkg.name}: {h_out[-240:]}")
        if hygiene_failures:
            findings.append(
                {
                    "code": "HYGIENE_FAILED",
                    "severity": "medium",
                    "detail": "; ".join(hygiene_failures[:3]),
                }
            )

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

        # 2. Base fast-fail / deadlock / tautology check (only meaningful when production code changed;
        # a test-only fix overlaid onto unchanged base production code is identical to head!)
        base_deadlocked = False
        base_tautology = False
        base_failed_fast = False
        base_wt = tmp / "base-wt"
        added_base = (
            run_git(cfg.repo_root, "worktree", "add", "--detach", str(base_wt), base_sha)
            if prod_files
            else None
        )
        if added_base is not None and added_base.code != 0:
            raise RuntimeError("Could not create base worktree for test quality")
        if added_base is not None:
            try:
                if (
                    cfg.worktree_setup_cmd
                    and run_worktree_setup(base_wt, cfg.repo_root, cfg.worktree_setup_cmd).code
                ):
                    raise RuntimeError("base_wt setup failed during test quality")
                for rel in test_files:
                    dst = base_wt / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes((wt / rel).read_bytes())

                any_failed = False
                for b_idx, (pkg, files, timeout) in enumerate(groups):
                    cmd, pkg_cwd = _build_test_command(
                        pkg, base_wt, files, int(timeout), junit_path=tmp / f"base-{b_idx}-junit.xml"
                    )
                    code, out = _run_cmd(cmd, pkg_cwd, timeout=timeout + 2.0)
                    if _unavailable(code, out):
                        base_deadlocked = True
                        findings.append(
                            {
                                "code": "DEADLOCK_ON_BASE",
                                "severity": "medium",
                                "detail": (
                                    f"Base check in {pkg.name} interrupted or timed out (exit {code}, {timeout}s budget)."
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

        # 3. Hunk-level + syntax-safe diff-line micro-mutation verification on detached head worktree
        mut_ran = False
        killed = 0
        survived: list[dict[str, Any]] = []
        skipped_hunks = 0
        micro_ran = False
        micro_killed = 0
        micro_survived: list[dict[str, Any]] = []
        micro_invalid = 0
        hunks = (
            extract_prod_hunks(wt, base_sha, head_sha, prod_files, max_hunks=max_hunks) if do_mutation else []
        )
        micro_mutants = (
            generate_micro_mutants(
                wt, base_sha, head_sha, prod_files, max_mutants=cfg.governance.micro_mutation_max
            )
            if do_mutation
            else []
        )
        if do_mutation and (hunks or micro_mutants) and head_ok and not base_deadlocked:
            mut_wt = tmp / "mut-wt"
            added_mut = run_git(cfg.repo_root, "worktree", "add", "--detach", str(mut_wt), head_sha)
            if added_mut.code != 0:
                raise RuntimeError("Could not create mutation worktree")
            else:
                unavailable = False
                mut_ran = bool(hunks)
                try:
                    if (
                        cfg.worktree_setup_cmd
                        and run_worktree_setup(mut_wt, cfg.repo_root, cfg.worktree_setup_cmd).code
                    ):
                        raise RuntimeError("mut_wt setup failed during test quality")
                    for idx, hunk in enumerate(hunks):
                        patch_file = tmp / f"hunk-{idx}.patch"
                        patch_file.write_text(hunk.patch_text, encoding="utf-8")
                        target = mut_wt / hunk.file
                        existed = target.exists() or target.is_symlink()
                        applied = run_git(mut_wt, "apply", "-R", "--recount", str(patch_file))
                        if applied.code != 0:
                            skipped_hunks += 1
                            unavailable = True
                            findings.append(
                                dict(
                                    code="MUTATION_UNAVAILABLE",
                                    severity="high",
                                    detail=f"Cannot reverse {hunk.file}:{hunk.start_line}",
                                )
                            )
                            break
                        try:
                            hunk_killed = False
                            for m_idx, (pkg, files, timeout) in enumerate(groups):
                                cmd, pkg_cwd = _build_test_command(
                                    pkg,
                                    mut_wt,
                                    files,
                                    int(timeout),
                                    junit_path=tmp / f"mut-{idx}-{m_idx}.xml",
                                )
                                code, out = _run_cmd(cmd, pkg_cwd, timeout=timeout + 2.0)
                                if _unavailable(code, out):
                                    unavailable = True
                                    findings.append(
                                        dict(
                                            code="MUTATION_UNAVAILABLE",
                                            severity="high",
                                            detail=f"{hunk.file}:{hunk.start_line} exit={code}",
                                        )
                                    )
                                    break
                                if code != 0:
                                    hunk_killed = True
                                    break
                            if unavailable:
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
                            if not existed:
                                target.unlink(missing_ok=True)
                            elif run_git(mut_wt, "checkout", "--", hunk.file).code:
                                raise RuntimeError(f"Cannot restore {hunk.file} after mutation")

                    # Advisory expression-level micro-mutants within strict wall-clock budget
                    budget_start = time.monotonic()
                    budget_sec = float(cfg.governance.micro_mutation_budget_seconds)
                    if unavailable:
                        micro_mutants = []
                    if micro_mutants:
                        micro_ran = True
                    for mm in micro_mutants:
                        if time.monotonic() - budget_start >= budget_sec:
                            break
                        target_f = mut_wt / mm.file
                        if not target_f.is_file():
                            continue
                        orig_lines = target_f.read_text(encoding="utf-8", errors="replace").splitlines(
                            keepends=True
                        )
                        idx_line = mm.line - 1
                        if idx_line < 0 or idx_line >= len(orig_lines):
                            continue
                        line_ending = "\n" if orig_lines[idx_line].endswith("\n") else ""
                        if orig_lines[idx_line].rstrip("\r\n") != mm.original:
                            continue
                        mut_lines = list(orig_lines)
                        mut_lines[idx_line] = mm.mutated + line_ending
                        target_f.write_text("".join(mut_lines), encoding="utf-8")
                        try:
                            mm_killed = False
                            mm_invalid = False
                            for mm_idx, (pkg, files, timeout) in enumerate(groups):
                                cmd, pkg_cwd = _build_test_command(
                                    pkg, mut_wt, files, int(timeout), junit_path=tmp / f"mm-{mm_idx}.xml"
                                )
                                code, out = _run_cmd(cmd, pkg_cwd, timeout=timeout + 2.0)
                                if code != 0:
                                    if _unavailable(code, out) or SYNTAX_ERR_RE.search(out):
                                        mm_invalid = True
                                    else:
                                        mm_killed = True
                                    break
                            if mm_invalid:
                                micro_invalid += 1
                            elif mm_killed:
                                micro_killed += 1
                            else:
                                micro_survived.append(
                                    {
                                        "file": mm.file,
                                        "line": mm.line,
                                        "kind": mm.kind,
                                        "original": mm.original.strip()[:120],
                                        "mutated": mm.mutated.strip()[:120],
                                    }
                                )
                        finally:
                            if run_git(mut_wt, "checkout", "--", mm.file).code:
                                raise RuntimeError(f"Cannot restore {mm.file} after mutation")
                finally:
                    run_git(cfg.repo_root, "worktree", "remove", "--force", str(mut_wt))

    if receipt == "test-quality.json" and (current_head(wt) != head_sha or run_git(wt, "diff", "--quiet", "HEAD").code):
        raise ValueError("Ticket head or tracked files changed during verify-tests")
    passed = head_ok and not findings
    report = {
        "ticket": state.ticket,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "at": utc_now(),
        "passed": passed,
        "prod_files": prod_files,
        "test_files": test_files,
        "batches": [
            {"package": pkg.name, "files": files, "timeout": budget} for pkg, files, budget in groups
        ],
        "head": {
            "passed": head_ok,
            "leaked_globals": all_leaked,
            "unhandled_rejections": all_unhandled,
            "hygiene_failures": hygiene_failures,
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
        "micro_mutation": {
            "ran": micro_ran,
            "total": len(micro_mutants),
            "killed": micro_killed,
            "survived": micro_survived,
            "invalid_skipped": micro_invalid,
        },
        "findings": findings,
    }
    store.write_json(receipt, report)
    return report
