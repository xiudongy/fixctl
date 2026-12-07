"""Deterministic 2-hop context pack builder (navigation index + delta expansion + domain checklists)."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig, strip_dot_slash
from fixctl.core.gates import scope_plan_files
from fixctl.core.git_ops import (
    changed_files,
    diff_patch_lines,
    is_production_file,
    run_git,
)
from fixctl.core.scan import run_pattern_scan
from fixctl.core.state import TicketState, TicketStore, utc_now

FUNC_DEF_RE = re.compile(
    r"\b(?:async\s+)?(?:function|def|class|fn|struct|interface|trait|type)\s+([A-Za-z_][A-Za-z0-9_]{2,})"
    r"|\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_][A-Za-z0-9_]{2,})"
    r"|\b(?:const|let|var)\s+([A-Za-z_][A-Za-z0-9_]{2,})\s*=\s*(?:async\s*)?(?:\(|function\b)"
)
# Language-agnostic shared-state / receiver member accesses (Python self, JS/TS/Java this, DOM els, Go/Rust/app state/store/ctx/cfg)
STATE_KEY_RE = re.compile(r"\b(state|self|this|store|ctx|config|cfg|cache|els)\.([A-Za-z_][A-Za-z0-9_]{2,})\b")
HUNK_CTX_RE = re.compile(r"^@@ [^@]+ @@\s*(.+)$")


def find_active_ticket_overlaps(
    tickets_root: Path,
    current_ticket: str,
    watched_files: list[str],
) -> list[dict[str, Any]]:
    """Detect other active (non-published, non-stopped) tickets touching the same files."""
    watched = {strip_dot_slash(f) for f in watched_files if f}
    if not watched or not tickets_root.is_dir():
        return []
    overlaps: list[dict[str, Any]] = []
    for tdir in sorted(tickets_root.iterdir()):
        if not tdir.is_dir() or tdir.name == current_ticket:
            continue
        if not (tdir / "state.json").is_file():
            continue
        other_store = TicketStore(tdir.name, tickets_root)
        try:
            other_state = other_store.read()
        except (OSError, ValueError, KeyError):
            continue
        if other_state.stopped or any(g.step == "publish" and g.passed for g in other_state.gates):
            continue
        other_files: set[str] = set(scope_plan_files(other_store.read_json("scope.json")))
        other_wt = Path(other_state.worktree) if other_state.worktree else None
        if (
            other_wt
            and other_wt.is_dir()
            and other_state.base_sha
            and other_state.head_sha
            and other_state.head_sha != other_state.base_sha
        ):
            other_files.update(
                strip_dot_slash(f) for f in changed_files(other_wt, other_state.base_sha, other_state.head_sha)
            )
        shared = sorted(watched & other_files)
        if shared:
            overlaps.append({"ticket": other_state.ticket or tdir.name, "files": shared})
    return overlaps


def extract_diff_symbols(
    worktree: Path,
    old_sha: str,
    new_sha: str,
    files: list[str],
    *,
    max_symbols: int = 12,
) -> dict[str, list[str]]:
    """Extract modified/enclosing function names and shared state keys (`state.x`, `els.x`, `self.x`)."""
    funcs: list[str] = []
    state_keys: list[str] = []
    seen_f: set[str] = set()
    seen_s: set[str] = set()

    for rel in files:
        diff_res = run_git(worktree, "diff", "--no-color", "-U1", f"{old_sha}..{new_sha}", "--", rel)
        if diff_res.code == 0:
            for line in diff_res.stdout.splitlines():
                hm = HUNK_CTX_RE.match(line)
                if hm:
                    for m in FUNC_DEF_RE.finditer(hm.group(1)):
                        name = m.group(1) or m.group(2) or m.group(3)
                        if name and name not in seen_f:
                            seen_f.add(name)
                            funcs.append(name)
        for line in diff_patch_lines(worktree, old_sha, new_sha, rel):
            for m in FUNC_DEF_RE.finditer(line):
                name = m.group(1) or m.group(2) or m.group(3)
                if name and name not in seen_f:
                    seen_f.add(name)
                    funcs.append(name)
            for sm in STATE_KEY_RE.finditer(line):
                key = f"{sm.group(1)}.{sm.group(2)}"
                if key not in seen_s:
                    seen_s.add(key)
                    state_keys.append(key)

    return {
        "functions": funcs[:max_symbols],
        "state_keys": state_keys[:max_symbols],
    }


def match_domain_checklists(checklists_root: Path, touched_files: list[str]) -> list[dict[str, str]]:
    """Load compact domain checklists under `.fixctl/checklists/*.md` matching any file in `touched_files`.

    A checklist file may declare a leading HTML comment or frontmatter line `<!-- globs: a/**, b/*.js -->`
    or `globs: ...`; if omitted, a checklist named `global.md` matches everything, and `<stem>.md`
    matches any path containing `<stem>`.
    """
    if not checklists_root.is_dir() or not touched_files:
        return []
    norm_files = [strip_dot_slash(f) for f in touched_files]
    matched: list[dict[str, str]] = []
    for md in sorted(checklists_root.glob("*.md")):
        try:
            text = md.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text:
            continue
        globs: list[str] = []
        first_lines = text.splitlines()[:5]
        for ln in first_lines:
            m = re.search(r"globs:\s*([^\n>]+)", ln, re.I)
            if m:
                globs = [g.strip().rstrip("-").strip() for g in m.group(1).split(",") if g.strip()]
                break
        is_match = False
        if globs:
            for g in globs:
                if any(fnmatch.fnmatch(f, g) or fnmatch.fnmatch(Path(f).name, g) for f in norm_files):
                    is_match = True
                    break
        elif md.stem.lower() == "global":
            is_match = True
        else:
            token = md.stem.lower()
            is_match = any(token in f.lower() for f in norm_files)

        if is_match:
            # Cap checklist length to keep context crisp (<= 20 lines)
            body = "\n".join(text.splitlines()[:20])
            matched.append({"file": md.name, "body": body})
    return matched


def build_context_pack(
    store: TicketStore,
    state: TicketState,
    cfg: FixctlConfig,
    *,
    prev_head: str = "",
    out_md: str = "context-pack.md",
    out_json: str = "context-pack.json",
    include_blind_safe_only: bool = False,
) -> dict[str, Any]:
    """Generate a deterministic navigation index (2-hop callers + state readers/writers + checklists).

    When `include_blind_safe_only=True` (for blind reviewers), omits fixer prose and `facts.md`.
    When `prev_head` is set, produces a Smart Delta Pack and auto-expands 2-hop refs if rework
    introduced new files or new shared state keys.
    """
    wt = Path(state.worktree) if state.worktree and Path(state.worktree).is_dir() else cfg.repo_root
    base_sha = state.base_sha
    head_sha = state.head_sha or base_sha
    diff_start = prev_head if (prev_head and prev_head != head_sha) else base_sha

    touched = (
        changed_files(wt, diff_start, head_sha)
        if (diff_start and head_sha and diff_start != head_sha)
        else []
    )
    if not touched:
        # Pre-fix mode: gather cited files from diagnosis.json and scope.json
        cited: list[str] = []
        diag = store.read_json("diagnosis.json")
        fwd = diag.get("first_wrong_decision")
        if isinstance(fwd, dict) and fwd.get("file"):
            cited.append(str(fwd["file"]))
        cited.extend(scope_plan_files(store.read_json("scope.json")))
        touched = list(dict.fromkeys(cited))

    prod_touched = [f for f in touched if is_production_file(f, cfg.package_for_file(f).test_globs)]

    # Delta vs expanded-delta detection
    delta_mode = "full"
    new_files_in_delta: list[str] = []
    new_state_keys_in_delta: list[str] = []
    if prev_head and prev_head != head_sha and base_sha:
        prior_files = set(changed_files(wt, base_sha, prev_head))
        new_files_in_delta = sorted(set(prod_touched) - prior_files)
        prior_syms = extract_diff_symbols(wt, base_sha, prev_head, list(prior_files))
        delta_syms = extract_diff_symbols(wt, prev_head, head_sha, prod_touched)
        new_state_keys_in_delta = sorted(set(delta_syms["state_keys"]) - set(prior_syms["state_keys"]))
        delta_mode = "expanded_delta" if (new_files_in_delta or new_state_keys_in_delta) else "delta"
        symbols = delta_syms
    elif diff_start and head_sha and diff_start != head_sha:
        symbols = extract_diff_symbols(wt, diff_start, head_sha, prod_touched)
    else:
        symbols = {"functions": [], "state_keys": []}

    # Build 2-hop reference map via fixed `run_pattern_scan`
    patterns: list[str] = []
    for fn in symbols["functions"][:6]:
        patterns.append(rf"\b{re.escape(fn)}\s*\(")
    for sk in symbols["state_keys"][:6]:
        patterns.append(re.escape(sk))

    two_hop_refs: list[dict[str, Any]] = []
    if patterns and wt.is_dir():
        scan = run_pattern_scan(wt, head_sha, patterns, max_hits_per_pattern=12)
        for group in scan.get("patterns", []):
            hits = group.get("hits", [])
            if hits:
                two_hop_refs.append(
                    {
                        "pattern": group["pattern"],
                        "count": group["count"],
                        "hits": [
                            {"file": h["file"], "line": h["line"], "snippet": h["snippet"]} for h in hits[:10]
                        ],
                    }
                )

    # Recent git history on touched production files
    recent_log: list[str] = []
    if prod_touched:
        lres = run_git(wt, "log", "--oneline", "-n", "8", head_sha, "--", *prod_touched)
        if lres.code == 0:
            recent_log = [ln.strip() for ln in lres.stdout.splitlines() if ln.strip()]

    # Diff stat
    stat_text = ""
    if diff_start and head_sha and diff_start != head_sha:
        sres = run_git(wt, "diff", "--stat", f"{diff_start}..{head_sha}")
        if sres.code == 0:
            stat_text = sres.stdout.strip()

    # Deterministic test quality summary (if already run for this head)
    tq = store.read_json("test-quality.json")
    tq_summary: dict[str, Any] | None = None
    if tq and tq.get("head_sha") == head_sha:
        tq_summary = {
            "passed": tq.get("passed"),
            "base": tq.get("base"),
            "head": {
                "passed": (tq.get("head") or {}).get("passed"),
                "leaked_globals": (tq.get("head") or {}).get("leaked_globals", []),
                "unhandled_rejections": (tq.get("head") or {}).get("unhandled_rejections", []),
            },
            "mutation": tq.get("mutation"),
            "micro_mutation": tq.get("micro_mutation"),
            "findings": tq.get("findings", []),
        }

    checklists = match_domain_checklists(cfg.checklists_root, prod_touched or touched)

    # Render concise markdown navigation pack
    md_lines = [
        f"# Context Pack: {state.ticket} (`{delta_mode}`)",
        "",
        "> Navigation starting index only — you remain free to inspect any file in the worktree.",
        "",
        f"- **Range**: `{diff_start[:10] if diff_start else 'n/a'}..{head_sha[:10] if head_sha else 'n/a'}`",
        f"- **Touched files ({len(touched)})**: {', '.join(f'`{f}`' for f in touched) or '(none)'}",
    ]
    if delta_mode == "expanded_delta":
        md_lines.append(
            f"- **Expanded delta triggers**: new_files={new_files_in_delta}, new_state_keys={new_state_keys_in_delta}"
        )
    if stat_text:
        md_lines.extend(["", "## Diff Stat", "```text", stat_text, "```"])
    if two_hop_refs:
        md_lines.extend(["", "## 2-Hop Callers & Shared State Map"])
        for grp in two_hop_refs:
            md_lines.append(f"- `{grp['pattern']}` ({grp['count']} hit(s)):")
            for h in grp["hits"]:
                md_lines.append(f"  - `{h['file']}:{h['line']}` — `{h['snippet']}`")
    if tq_summary is not None:
        mut = tq_summary.get("mutation") or {}
        mm = tq_summary.get("micro_mutation") or {}
        md_lines.extend(
            [
                "",
                "## Deterministic Test Quality Report (`test-quality.json`)",
                f"- passed={tq_summary['passed']} | base={tq_summary['base']} | "
                f"hunk_mutants: killed={mut.get('killed', 0)}/{mut.get('total_hunks', 0)} | "
                f"micro_mutants: killed={mm.get('killed', 0)}/{mm.get('total', 0)} "
                f"(survived={len(mm.get('survived', []))}, invalid={mm.get('invalid_skipped', 0)})",
            ]
        )
        for f in tq_summary.get("findings", []):
            md_lines.append(f"  - [{f.get('severity')}] `{f.get('code')}`: {f.get('detail')}")
        for sm in mm.get("survived", [])[:6]:
            md_lines.append(
                f"  - [advisory micro-mutant] `{sm.get('file')}:{sm.get('line')}` ({sm.get('kind')}): "
                f"`{sm.get('original')}` -> `{sm.get('mutated')}` still passed all tests"
            )
    if checklists and not include_blind_safe_only:
        md_lines.extend(["", "## Matched Domain Checklists"])
        for cl in checklists:
            md_lines.extend([f"### `{cl['file']}`", cl["body"], ""])
    if recent_log:
        md_lines.extend(["", "## Recent Commits on Touched Files", "```text", *recent_log, "```"])

    store.path(out_md).write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    payload: dict[str, Any] = {
        "ticket": state.ticket,
        "generated_at": utc_now(),
        "delta_mode": delta_mode,
        "diff_start": diff_start,
        "head_sha": head_sha,
        "touched_files": touched,
        "prod_files": prod_touched,
        "new_files_in_delta": new_files_in_delta,
        "new_state_keys_in_delta": new_state_keys_in_delta,
        "symbols": symbols,
        "two_hop_refs": two_hop_refs,
        "checklists": [c["file"] for c in checklists],
        "test_quality": tq_summary,
        "markdown_file": str(store.path(out_md)),
    }
    store.write_json(out_json, payload)
    return payload


def build_ticket_summary(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> dict[str, Any]:
    """Build a compact orchestrator digest (verdicts, finding IDs/severities, counts) without full prose."""
    passed_steps = list(dict.fromkeys(g.step for g in state.gates if g.passed))
    review_summaries: list[dict[str, Any]] = []
    for rev in state.reviews:
        rdata = store.read_json(rev.file)
        if not rdata:
            review_summaries.append({"id": rev.id, "kind": rev.kind, "round": rev.round, "status": "pending"})
            continue
        findings = [
            {
                "id": str(f.get("id", "")),
                "severity": str(f.get("severity", "")),
                "file": str(f.get("file") or f.get("location") or ""),
                "title": str(f.get("title", ""))[:100],
            }
            for f in (rdata.get("findings") or [])
            if isinstance(f, dict) and str(f.get("severity", "")).lower() != "note"
        ]
        review_summaries.append(
            {
                "id": rev.id,
                "kind": rev.kind,
                "round": rev.round,
                "verdict": str(rdata.get("verdict", "")),
                "actionable_count": len(findings),
                "findings": findings,
            }
        )

    watched: list[str] = []
    wt = Path(state.worktree) if state.worktree and Path(state.worktree).is_dir() else None
    if wt and state.base_sha and state.head_sha and state.head_sha != state.base_sha:
        watched = changed_files(wt, state.base_sha, state.head_sha)
    else:
        watched = scope_plan_files(store.read_json("scope.json"))
    overlaps = find_active_ticket_overlaps(cfg.tickets_root, state.ticket, watched)

    tq = store.read_json("test-quality.json")
    tq_short = (
        {
            "passed": tq.get("passed"),
            "hunk_killed": (tq.get("mutation") or {}).get("killed", 0),
            "hunk_total": (tq.get("mutation") or {}).get("total_hunks", 0),
            "micro_survived": len((tq.get("micro_mutation") or {}).get("survived", [])),
        }
        if tq
        else None
    )
    scope_bytes = len(store.path("scope.json").read_bytes()) if store.path("scope.json").is_file() else 0

    return {
        "ticket": state.ticket,
        "title": state.title,
        "tier": state.tier.value,
        "base_sha": state.base_sha[:12],
        "head_sha": state.head_sha[:12] if state.head_sha else "",
        "stopped": state.stopped,
        "passed_steps": passed_steps,
        "scope_bytes": scope_bytes,
        "scope_limit_bytes": cfg.governance.scope_max_bytes,
        "reviews": review_summaries,
        "test_quality": tq_short,
        "active_ticket_overlaps": overlaps,
    }
