"""Safe Git helpers for worktrees, diff inspection, base verification, and drift detection."""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fixctl.core.config import DEFAULT_TEST_GLOBS, strip_dot_slash


@dataclass(frozen=True)
class CmdResult:
    code: int
    stdout: str
    stderr: str

    @property
    def output(self) -> str:
        return (self.stdout + ("\n" + self.stderr if self.stderr else "")).strip()


def run_git(cwd: Path, *args: str, timeout: float = 60.0) -> CmdResult:
    proc = subprocess.run(
        ["git", "-c", "core.quotePath=false", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
    )
    return CmdResult(proc.returncode, proc.stdout, proc.stderr)


def is_git_repo(path: Path) -> bool:
    return run_git(path, "rev-parse", "--is-inside-work-tree").code == 0


def current_head(path: Path) -> str:
    res = run_git(path, "rev-parse", "HEAD")
    if res.code != 0:
        raise RuntimeError(f"git rev-parse HEAD failed in {path}: {res.stderr.strip()}")
    return res.stdout.strip()


def resolve_ref(path: Path, ref: str) -> str | None:
    res = run_git(path, "rev-parse", "--verify", f"{ref}^{{commit}}")
    return res.stdout.strip() if res.code == 0 else None


def is_ancestor(repo: Path, ancestor_sha: str, descendant_sha: str) -> bool:
    """Return True if `ancestor_sha` is a valid Git commit and an ancestor of `descendant_sha`."""
    if not ancestor_sha or not descendant_sha:
        return False
    return run_git(repo, "merge-base", "--is-ancestor", ancestor_sha, descendant_sha).code == 0


def file_exists_at_sha(repo: Path, sha: str, file_path: str) -> bool:
    """Return True if `file_path` exists in the Git tree at `sha`."""
    norm = strip_dot_slash(file_path)
    if not sha or not norm:
        return False
    return run_git(repo, "cat-file", "-e", f"{sha}:{norm}").code == 0


def detect_default_branch(path: Path) -> str:
    res = run_git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if res.code == 0:
        branch = res.stdout.strip().removeprefix("origin/")
        if branch:
            return branch
    for candidate in ("main", "master"):
        if resolve_ref(path, f"origin/{candidate}") or resolve_ref(path, candidate):
            return candidate
    res = run_git(path, "rev-parse", "--abbrev-ref", "HEAD")
    name = res.stdout.strip()
    return name if res.code == 0 and name and name != "HEAD" else "main"


def detect_github_repo(path: Path) -> str:
    res = run_git(path, "remote", "get-url", "origin")
    if res.code != 0:
        return ""
    url = res.stdout.strip()
    match = re.search(r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$", url)
    return match.group(1) if match else ""


def detect_remote_user(path: Path, remote: str = "origin") -> str:
    """Extract embedded HTTPS username (e.g. `https://<user>@github.com/...`) if present."""
    res = run_git(path, "remote", "get-url", remote)
    if res.code != 0:
        return ""
    url = res.stdout.strip()
    match = re.match(r"^https?://([A-Za-z0-9_.-]+)@[^/\s]+/", url)
    if not match:
        return ""
    user = match.group(1)
    # Ignore placeholder token usernames
    if user.lower() in ("git", "x-access-token", "oauth2"):
        return ""
    return user


def rebase_worktree(worktree: Path, target_sha: str, *, timeout: float = 120.0) -> tuple[bool, str, list[str]]:
    """Safely rebase `worktree` onto `target_sha`, aborting cleanly on any conflict.

    Returns `(ok, head_or_error, conflicted_files)`.
    """
    if is_dirty(worktree):
        return False, "worktree has uncommitted changes; commit or clean before rebasing", []
    res = run_git(worktree, "rebase", target_sha, timeout=timeout)
    if res.code == 0:
        return True, current_head(worktree), []
    conf = run_git(worktree, "diff", "--name-only", "--diff-filter=U")
    conflicts = [ln.strip() for ln in conf.stdout.splitlines() if ln.strip()] if conf.code == 0 else []
    run_git(worktree, "rebase", "--abort")
    detail = (res.stderr or res.stdout or "git rebase failed").strip()
    return False, detail, conflicts


EPHEMERAL_CACHE_PREFIXES = (
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "__pycache__/",
)


def _is_ephemeral_untracked(porcelain_line: str) -> bool:
    if not porcelain_line.startswith("?? "):
        return False
    path = porcelain_line[3:].strip().strip('"')
    parts = path.split("/")
    if any(p in ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache") for p in parts):
        return True
    return path.startswith(EPHEMERAL_CACHE_PREFIXES) or path.endswith(".pyc")


def is_dirty(path: Path) -> bool:
    res = run_git(path, "status", "--porcelain")
    if res.code != 0:
        return False
    return any(line.strip() and not _is_ephemeral_untracked(line) for line in res.stdout.splitlines())


def ensure_worktree(
    repo_root: Path,
    worktree_path: Path,
    branch: str,
    base_sha: str,
    *,
    force_reset: bool = False,
) -> Path:
    worktree_path = worktree_path.resolve()
    if worktree_path.exists() and (worktree_path / ".git").exists():
        return worktree_path
    worktree_path.parent.mkdir(parents=True, exist_ok=True)
    branch_ref = resolve_ref(repo_root, f"refs/heads/{branch}")
    if branch_ref is not None:
        if branch_ref != base_sha and not force_reset:
            raise RuntimeError(
                f"Branch {branch!r} already exists at {branch_ref[:10]} (expected base {base_sha[:10]}). "
                "Delete/rename it or pass --force."
            )
        if force_reset and branch_ref != base_sha:
            run_git(repo_root, "branch", "-f", branch, base_sha)
        res = run_git(repo_root, "worktree", "add", str(worktree_path), branch)
    else:
        res = run_git(repo_root, "worktree", "add", "-b", branch, str(worktree_path), base_sha)
    if res.code != 0:
        raise RuntimeError(f"Failed to create worktree {worktree_path}: {res.stderr.strip()}")
    return worktree_path


def remove_worktree(repo_root: Path, worktree_path: Path) -> None:
    if not worktree_path.exists():
        return
    run_git(repo_root, "worktree", "remove", "--force", str(worktree_path))


def changed_files(repo: Path, base_sha: str, head_sha: str) -> list[str]:
    res = run_git(repo, "diff", "--no-renames", "--name-only", f"{base_sha}..{head_sha}")
    if res.code != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def diff_numstat(repo: Path, base_sha: str, head_sha: str) -> dict[str, tuple[int, int]]:
    res = run_git(repo, "diff", "--no-renames", "--numstat", f"{base_sha}..{head_sha}")
    stats: dict[str, tuple[int, int]] = {}
    if res.code != 0:
        return stats
    for line in res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        add_s, del_s, path = parts
        added = int(add_s) if add_s.isdigit() else 0
        deleted = int(del_s) if del_s.isdigit() else 0
        stats[path] = (added, deleted)
    return stats


def diff_patch_lines(repo: Path, base_sha: str, head_sha: str, file_path: str) -> list[str]:
    res = run_git(repo, "diff", "-U0", "--no-color", f"{base_sha}..{head_sha}", "--", file_path)
    if res.code != 0:
        return []
    out: list[str] = []
    for line in res.stdout.splitlines():
        if (line.startswith("+") and not line.startswith("+++")) or (
            line.startswith("-") and not line.startswith("---")
        ):
            out.append(line[1:])
    return out


def verify_citation(repo: Path, file_path: str, line: int, sha: str) -> tuple[bool, str]:
    """Verify `file:line@sha` exists in git object database and line is within bounds."""
    if line < 1:
        return False, f"invalid line number {line} for {file_path}"
    res = run_git(repo, "show", f"{sha}:{file_path}")
    if res.code != 0:
        return False, f"citation {file_path}:{line}@{sha[:8]} not found in git"
    total_lines = len(res.stdout.splitlines())
    if line > total_lines:
        return False, f"citation {file_path}:{line}@{sha[:8]} exceeds file length ({total_lines} lines)"
    return True, ""


def lines_touched_near(
    repo: Path, old_sha: str, new_sha: str, file_path: str, line: int, radius: int = 10
) -> bool:
    """Return True if `old_sha..new_sha` modified any line within `radius` lines of `line` in `file_path`."""
    res = run_git(repo, "diff", "-U0", "--no-color", f"{old_sha}..{new_sha}", "--", file_path)
    if res.code != 0 or not res.stdout.strip():
        return False
    hunk_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    for raw in res.stdout.splitlines():
        m = hunk_re.match(raw)
        if not m:
            continue
        start = int(m.group(1))
        count = int(m.group(2)) if m.group(2) is not None else 1
        end = start + max(count, 1) - 1
        if not (end < line - radius or start > line + radius):
            return True
    return False


NON_PROD_SUFFIXES = (".md", ".rst", ".txt", ".adoc", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".lock")
NON_PROD_DIRS = ("docs/", ".github/", ".vscode/", ".idea/", ".fixctl/")


def is_test_file(rel_path: str, test_globs: Sequence[str] = DEFAULT_TEST_GLOBS) -> bool:
    norm = strip_dot_slash(rel_path)
    # A migration such as 0038_payment_intents_is_test.sql is production data.
    if test_globs == DEFAULT_TEST_GLOBS and norm.lower().endswith(".sql"):
        return any(part in ("test", "tests", "__tests__", "spec", "specs") for part in norm.lower().split("/")[:-1])
    for pattern in test_globs:
        if fnmatch.fnmatch(norm, pattern):
            return True
        if pattern.startswith("**/") and fnmatch.fnmatch(norm, pattern[3:]):
            return True
    parts = norm.lower().split("/")
    name = parts[-1]
    if any(p in ("test", "tests", "__tests__", "spec", "specs") for p in parts[:-1]):
        return True
    return bool(re.search(r"(?:^test_|_test\.|\.test\.|\.spec\.|Test\.java$|Tests\.java$|IT\.java$)", name))


def is_production_file(rel_path: str, test_globs: Sequence[str] = DEFAULT_TEST_GLOBS) -> bool:
    norm = strip_dot_slash(rel_path)
    if is_test_file(norm, test_globs):
        return False
    low = norm.lower()
    if low.endswith(NON_PROD_SUFFIXES) or low.startswith(NON_PROD_DIRS):
        return False
    return low not in ("readme", "license", "changelog", ".gitignore", ".fixctl.toml")


def run_worktree_setup(
    worktree: Path,
    repo_root: Path,
    setup_cmd: str,
    *,
    timeout: float = 120.0,
) -> CmdResult:
    """Execute optional configured `worktree_setup_cmd` inside a newly created worktree."""
    cmd = setup_cmd.strip()
    if not cmd:
        return CmdResult(0, "", "")
    env = {
        **os.environ,
        "FIXCTL_REPO_ROOT": str(repo_root.resolve()),
        "FIXCTL_WORKTREE": str(worktree.resolve()),
    }
    proc = subprocess.run(
        cmd,
        shell=True,
        cwd=str(worktree),
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
    )
    return CmdResult(proc.returncode, proc.stdout, proc.stderr)


def check_branch_drift(
    repo_root: Path,
    base_sha: str,
    default_branch: str,
    watched_files: Sequence[str],
    *,
    fetch: bool = False,
    max_commits_behind: int = 0,
    fetch_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Check whether `origin/<default_branch>` (or local `<default_branch>`) moved ahead of `base_sha`
    and whether any commits touched `watched_files`."""
    fetched = False
    fetch_error = ""
    if fetch:
        if fetch_env is not None:
            proc = subprocess.run(
                ["git", "-c", "core.quotePath=false", "-C", str(repo_root), "fetch", "origin", "--quiet"],
                env=fetch_env,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=30.0,
            )
            fres = CmdResult(proc.returncode, proc.stdout, proc.stderr)
        else:
            fres = run_git(repo_root, "fetch", "origin", "--quiet", timeout=30.0)
        if fres.code == 0:
            fetched = True
        else:
            fetch_error = fres.stderr.strip()

    target_ref = f"origin/{default_branch}"
    latest_sha = resolve_ref(repo_root, target_ref)
    if not latest_sha:
        target_ref = default_branch
        latest_sha = resolve_ref(repo_root, target_ref) or base_sha

    if not base_sha or latest_sha == base_sha:
        return {
            "drifted": False,
            "base_sha": base_sha,
            "latest_sha": latest_sha,
            "target_ref": target_ref,
            "commits_behind": 0,
            "overlapping_files": [],
            "recent_commits": [],
            "fetched": fetched,
            "fetch_error": fetch_error,
        }

    cnt_res = run_git(repo_root, "rev-list", "--count", f"{base_sha}..{latest_sha}")
    commits_behind = (
        int(cnt_res.stdout.strip()) if cnt_res.code == 0 and cnt_res.stdout.strip().isdigit() else 0
    )

    changed_on_default = set(changed_files(repo_root, base_sha, latest_sha))
    watched_norm = {strip_dot_slash(f) for f in watched_files if f}
    overlapping = sorted(changed_on_default & watched_norm)

    log_args = ["log", "--oneline", "-n", "10", f"{base_sha}..{latest_sha}"]
    if overlapping:
        log_args.extend(["--", *overlapping])
    log_res = run_git(repo_root, *log_args)
    recent_commits = (
        [ln.strip() for ln in log_res.stdout.splitlines() if ln.strip()] if log_res.code == 0 else []
    )

    drifted = bool(overlapping) or (max_commits_behind > 0 and commits_behind >= max_commits_behind)
    return {
        "drifted": drifted,
        "base_sha": base_sha,
        "latest_sha": latest_sha,
        "target_ref": target_ref,
        "commits_behind": commits_behind,
        "overlapping_files": overlapping,
        "recent_commits": recent_commits,
        "fetched": fetched,
        "fetch_error": fetch_error,
    }
