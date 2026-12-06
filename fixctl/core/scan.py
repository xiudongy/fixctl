"""Language-agnostic same-defect pattern scanner (`rg` with `git grep` fallback)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from fixctl.core.git_ops import run_git


def run_pattern_scan(
    worktree: Path,
    base_sha: str,
    patterns: list[str],
    *,
    max_hits_per_pattern: int = 40,
    subpath: str = "",
) -> dict[str, Any]:
    """Scan the repository for candidate sibling-defect sites matching regex `patterns`."""
    rg = shutil.which("rg")
    results: list[dict[str, Any]] = []
    truncated: list[str] = []
    target_arg = subpath if subpath else "."

    for pattern in patterns:
        hits: list[dict[str, Any]] = []
        if rg:
            # Run `rg` with cwd=worktree, `--no-ignore-parent` (so outer `.gitignore`'s
            # `.fixctl/` rule never hides a worktree living under `.fixctl/worktrees/<TICKET>`),
            # and relative target so `!.fixctl/**` only excludes `<worktree>/.fixctl/**`.
            proc = subprocess.run(
                [
                    rg,
                    "-n",
                    "--no-heading",
                    "--color=never",
                    "--no-ignore-parent",
                    "--glob",
                    "!.fixctl/**",
                    "--glob",
                    "!.git/**",
                    "-e",
                    pattern,
                    target_arg,
                ],
                cwd=str(worktree),
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=30,
            )
            lines = proc.stdout.splitlines() if proc.returncode in (0, 1) else []
            for raw in lines:
                parts = raw.split(":", 2)
                if len(parts) != 3:
                    continue
                fpath, lineno_s, snippet = parts
                if not lineno_s.isdigit():
                    continue
                rel_p = Path(fpath)
                if rel_p.is_absolute():
                    try:
                        rel = rel_p.resolve().relative_to(worktree.resolve()).as_posix()
                    except ValueError:
                        rel = fpath
                else:
                    rel = rel_p.as_posix().removeprefix("./")
                hits.append(
                    {
                        "file": rel,
                        "line": int(lineno_s),
                        "sha": base_sha,
                        "citation": f"{rel}:{lineno_s}@{base_sha[:12]}",
                        "snippet": snippet.strip()[:160],
                    }
                )
        else:
            args = ["grep", "-n", "-E", pattern]
            if subpath:
                args.extend(["--", subpath])
            res = run_git(worktree, *args, timeout=30)
            if res.code == 0:
                for raw in res.stdout.splitlines():
                    parts = raw.split(":", 2)
                    if len(parts) == 3 and parts[1].isdigit():
                        rel, lineno_s, snippet = parts
                        hits.append(
                            {
                                "file": rel,
                                "line": int(lineno_s),
                                "sha": base_sha,
                                "citation": f"{rel}:{lineno_s}@{base_sha[:12]}",
                                "snippet": snippet.strip()[:160],
                            }
                        )

        if len(hits) > max_hits_per_pattern:
            truncated.append(f"{pattern} ({len(hits)} hits, capped to {max_hits_per_pattern})")
            hits = hits[:max_hits_per_pattern]

        results.append({"pattern": pattern, "count": len(hits), "hits": hits})

    return {
        "base_sha": base_sha,
        "patterns": results,
        "truncated": truncated,
        "total_hits": sum(r["count"] for r in results),
    }
