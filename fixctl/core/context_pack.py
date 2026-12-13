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


def match_domain_checklists(
    checklists_root: Path,
    touched_files: list[str],
    *,
    diff_text: str = "",
    risk_triggers: list[str] | tuple[str, ...] = (),
    max_total_chars: int = 4096,
) -> list[dict[str, str]]:
    """Load compact domain checklists under `.fixctl/checklists/*.md` matching `touched_files`, `diff_text`, or `risk_triggers`.

    Supported leading header directives (first 8 lines, plain or inside `<!-- ... -->`):
    - `globs:` or `match_paths:` comma-separated file globs
    - `match_regex:` regex matched against changed diff text / file content snippets
    - `risk_triggers:` comma-separated risk trigger names (e.g. `sql_query_mutation, concurrency_lock`)
    If no explicit directives exist, `global.md` matches everything, and `<stem>.md` matches any path containing `<stem>`.
    """
    if not checklists_root.is_dir():
        return []
    if not touched_files and not diff_text and not risk_triggers:
        return []
    norm_files = [strip_dot_slash(f) for f in touched_files]
    trigger_set = {str(t).strip().lower() for t in risk_triggers if str(t).strip()}
    matched: list[dict[str, str]] = []
    total_chars = 0
    for md in sorted(checklists_root.glob("*.md")):
        try:
            text = md.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text:
            continue
        globs: list[str] = []
        regexes: list[str] = []
        triggers: set[str] = set()
        first_lines = text.splitlines()[:8]
        for ln in first_lines:
            clean_ln = re.sub(r"<!--|-->", "", ln).strip()
            mg = re.search(r"^(?:globs|match_paths):\s*(.+)$", clean_ln, re.I)
            if mg:
                globs.extend(g.strip() for g in mg.group(1).split(",") if g.strip())
                continue
            mr = re.search(r"^match_regex:\s*(.+)$", clean_ln, re.I)
            if mr and mr.group(1).strip():
                regexes.append(mr.group(1).strip())
                continue
            mt = re.search(r"^risk_triggers:\s*(.+)$", clean_ln, re.I)
            if mt:
                triggers.update(t.strip().lower() for t in mt.group(1).split(",") if t.strip())
                continue

        has_explicit = bool(globs or regexes or triggers)
        is_match = False
        match_reason = ""
        if globs and norm_files:
            for g in globs:
                if any(fnmatch.fnmatch(f, g) or fnmatch.fnmatch(Path(f).name, g) for f in norm_files):
                    is_match = True
                    match_reason = f"glob:{g}"
                    break
        if not is_match and triggers and trigger_set and (triggers & trigger_set):
            is_match = True
            match_reason = f"risk:{','.join(sorted(triggers & trigger_set))}"
        if not is_match and regexes and diff_text:
            for pat in regexes:
                try:
                    if re.search(pat, diff_text, re.I):
                        is_match = True
                        match_reason = f"regex:{pat[:40]}"
                        break
                except re.error:
                    continue
        if not is_match and not has_explicit:
            if md.stem.lower() == "global":
                is_match = True
                match_reason = "global"
            elif norm_files:
                token = md.stem.lower()
                if any(token in f.lower() for f in norm_files):
                    is_match = True
                    match_reason = f"stem:{token}"

        if is_match:
            # Cap checklist length to keep context crisp (<= 20 lines) and respect total byte budget
            body = "\n".join(text.splitlines()[:20])
            if total_chars + len(body) > max_total_chars and matched:
                break
            total_chars += len(body)
            matched.append({"file": md.name, "body": body, "matched_by": match_reason})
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
        # Pre-fix mode: gather cited files from diagnosis.json (first_wrong_decision + evidence) and scope.json
        cited: list[str] = []
        diag = store.read_json("diagnosis.json")
        fwd = diag.get("first_wrong_decision")
        if isinstance(fwd, dict) and fwd.get("file"):
            cited.append(strip_dot_slash(str(fwd["file"])))
        for ev in diag.get("evidence") or []:
            if isinstance(ev, dict) and ev.get("file"):
                cited.append(strip_dot_slash(str(ev["file"])))
            elif isinstance(ev, str):
                for m in re.finditer(r"([A-Za-z0-9_./-]+\.[A-Za-z0-9_]+):\d+@[0-9a-f]{7,40}", ev):
                    cited.append(strip_dot_slash(m.group(1)))
        cited.extend(scope_plan_files(store.read_json("scope.json")))
        touched = list(dict.fromkeys(f for f in cited if f))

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

    # Deterministic base-vs-fix verification summary (when pre-review verify already ran for this head)
    verify_data = store.read_json("verify.json")
    verify_summary: dict[str, Any] | None = None
    if verify_data and verify_data.get("head_sha") == head_sha:
        b_acs = (verify_data.get("base") or {}).get("acs") or {}
        f_acs = (verify_data.get("fix") or {}).get("acs") or {}
        ac_rows = {
            ac_id: {
                "base": (b_acs.get(ac_id) or {}).get("status", "missing"),
                "fix": (f_acs.get(ac_id) or {}).get("status", "missing"),
            }
            for ac_id in sorted(set(b_acs) | set(f_acs))
        }
        verify_summary = {
            "base_exit": (verify_data.get("base") or {}).get("exit_code"),
            "fix_exit": (verify_data.get("fix") or {}).get("exit_code"),
            "acs": ac_rows,
        }

    # Collect compact diff/risk signals for pattern-triggered checklists
    diff_snippet_lines: list[str] = []
    if diff_start and head_sha and diff_start != head_sha:
        for rel in (prod_touched or touched)[:12]:
            diff_snippet_lines.extend(diff_patch_lines(wt, diff_start, head_sha, rel)[:80])
    else:
        # Pre-fix: probe cited snippets/change descriptions from diagnosis & scope for regex checklist triggers
        diag_pre = store.read_json("diagnosis.json")
        scope_pre = store.read_json("scope.json")
        fwd_pre = diag_pre.get("first_wrong_decision")
        if isinstance(fwd_pre, dict) and fwd_pre.get("why"):
            diff_snippet_lines.append(str(fwd_pre["why"]))
        for site in scope_pre.get("fix_plan") or []:
            if isinstance(site, dict) and site.get("change"):
                diff_snippet_lines.append(str(site["change"]))
    risk_data = store.read_json("risk.json")
    risk_triggers = list(risk_data.get("triggers") or []) if isinstance(risk_data, dict) else []
    checklists = match_domain_checklists(
        cfg.checklists_root,
        prod_touched or touched,
        diff_text="\n".join(diff_snippet_lines),
        risk_triggers=risk_triggers,
    )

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
    if verify_summary is not None:
        md_lines.extend(
            [
                "",
                "## Deterministic Base-vs-Fix Verification (`verify.json`)",
                f"- base exit={verify_summary['base_exit']} | fix exit={verify_summary['fix_exit']}",
            ]
        )
        for ac_id, pair in verify_summary["acs"].items():
            md_lines.append(f"  - `{ac_id}`: base={pair['base']} -> fix={pair['fix']}")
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
        "verify": verify_summary,
        "markdown_file": str(store.path(out_md)),
    }
    store.write_json(out_json, payload)
    return payload


def _finding_summary_text(f: dict[str, Any]) -> str:
    return str(f.get("title") or f.get("summary") or "").strip()


def _finding_detail_text(f: dict[str, Any]) -> str:
    return str(f.get("evidence") or f.get("detail") or f.get("description") or "").strip()


def build_rework_pack(
    store: TicketStore,
    state: TicketState,
    cfg: FixctlConfig,
    *,
    round_num: int,
    out_md: str = "",
    out_json: str = "",
) -> dict[str, Any]:
    """Build a compact, self-contained stateless rework pack for a fresh short-context `fixer` worker.

    Includes ONLY open `action='fix'` findings from `dispositions-<round>.json`, their exact diff hunks,
    matched domain checklists, and any failing deterministic `test-quality.json` items — avoiding 300K
    multi-round context snowballing.
    """
    wt = Path(state.worktree) if state.worktree and Path(state.worktree).is_dir() else cfg.repo_root
    out_md = out_md or f"rework-pack-R{round_num}.md"
    out_json = out_json or f"rework-pack-R{round_num}.json"

    disp = store.read_json(f"dispositions-{round_num}.json")
    raw_disp_items = disp.get("items")
    disp_items = raw_disp_items if isinstance(raw_disp_items, list) else []
    fix_ids: dict[str, dict[str, Any]] = {}
    for item in disp_items:
        if isinstance(item, dict) and str(item.get("action", "")).lower() == "fix":
            key = str(item.get("finding", "")).strip()
            if key:
                fix_ids[key] = item

    # Resolve full finding details from review files in this round
    resolved_findings: list[dict[str, Any]] = []
    target_files: list[str] = []
    seen_files: set[str] = set()
    for rev in state.reviews:
        if rev.round != round_num or rev.kind == "plan":
            continue
        rdata = store.read_json(rev.file)
        for f in rdata.get("findings") or []:
            if not isinstance(f, dict):
                continue
            fid = str(f.get("id", "")).strip()
            qualified = f"{rev.id}:{fid}" if fid else ""
            matched_disp = fix_ids.get(qualified) or fix_ids.get(fid)
            if fix_ids and not matched_disp:
                continue
            if not fix_ids and str(f.get("severity", "")).lower() == "note":
                continue
            fpath = strip_dot_slash(str(f.get("file") or f.get("location") or "").split(":", 1)[0].strip())
            if fpath and fpath not in seen_files:
                seen_files.add(fpath)
                target_files.append(fpath)
            resolved_findings.append(
                {
                    "review_id": rev.id,
                    "id": qualified or fid,
                    "severity": str(f.get("severity", "")).lower(),
                    "file": fpath,
                    "line": f.get("line", ""),
                    "summary": _finding_summary_text(f),
                    "evidence": _finding_detail_text(f),
                    "disposition_note": str((matched_disp or {}).get("evidence", "")).strip(),
                }
            )

    # Extract compact diff hunks for ONLY the target files (base..head)
    hunks: dict[str, str] = {}
    diff_lines_all: list[str] = []
    if state.base_sha and state.head_sha and state.base_sha != state.head_sha:
        for rel in target_files[:10]:
            dres = run_git(wt, "diff", "--no-color", "-U2", f"{state.base_sha}..{state.head_sha}", "--", rel)
            if dres.code == 0 and dres.stdout.strip():
                lines = dres.stdout.splitlines()[:120]
                hunks[rel] = "\n".join(lines)
                diff_lines_all.extend(lines)

    risk_data = store.read_json("risk.json")
    risk_triggers = list(risk_data.get("triggers") or []) if isinstance(risk_data, dict) else []
    checklists = match_domain_checklists(
        cfg.checklists_root,
        target_files,
        diff_text="\n".join(diff_lines_all),
        risk_triggers=risk_triggers,
    )

    tq = store.read_json("test-quality.json")
    tq_findings = [
        f
        for f in (tq.get("findings") or [])
        if isinstance(f, dict) and str(f.get("severity", "")).lower() in ("critical", "high", "medium")
    ] if (tq and tq.get("head_sha") == state.head_sha) else []

    md_lines = [
        f"# Stateless Rework Pack: {state.ticket} (Round R{round_num})",
        "",
        "> Start a FRESH short-context fixer session. Fix ONLY the open findings below, add/update focused tests, and create one clean commit.",
        "",
        f"- **Base**: `{state.base_sha[:12]}` | **Current Head**: `{state.head_sha[:12]}`",
        f"- **Target Files ({len(target_files)})**: {', '.join(f'`{f}`' for f in target_files) or '(see findings)'}",
        f"- **Open Findings ({len(resolved_findings)})**:",
    ]
    for rf in resolved_findings:
        loc = f"{rf['file']}:{rf['line']}" if rf["file"] and rf["line"] else rf["file"] or "-"
        md_lines.append(f"  - **[{rf['severity'].upper()}] `{rf['id']}`** (`{loc}`): {rf['summary']}")
        if rf["evidence"]:
            md_lines.append(f"    - Evidence: {rf['evidence'][:500]}")
        if rf["disposition_note"]:
            md_lines.append(f"    - Plan: {rf['disposition_note'][:300]}")
    ci_failures = current_failures(store, state)
    if ci_failures:
        md_lines.extend(["", "## Other blockers on this exact head", *ci_failures])
    if tq_findings:
        md_lines.extend(["", "## Deterministic Test Quality Findings"])
        for tf in tq_findings:
            md_lines.append(f"- [{tf.get('severity')}] `{tf.get('code')}`: {tf.get('detail')}")
    if checklists:
        md_lines.extend(["", "## Matched Domain Checklists"])
        for cl in checklists:
            md_lines.extend([f"### `{cl['file']}`", cl["body"], ""])
    if hunks:
        md_lines.extend(["", "## Current Diff Hunks on Target Files"])
        for rel, patch in hunks.items():
            md_lines.extend([f"### `{rel}`", "```diff", patch, "```"])

    store.path(out_md).write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    payload: dict[str, Any] = {
        "ticket": state.ticket,
        "round": round_num,
        "generated_at": utc_now(),
        "head_sha": state.head_sha,
        "target_files": target_files,
        "findings": resolved_findings,
        "checklists": [c["file"] for c in checklists],
        "other_blockers": ci_failures,
        "test_quality_findings": tq_findings,
        "markdown_file": str(store.path(out_md)),
    }
    store.write_json(out_json, payload)
    return payload


def build_shard_context_pack(
    store: TicketStore,
    state: TicketState,
    cfg: FixctlConfig,
    shard: dict[str, Any],
    all_shards: list[dict[str, Any]],
    *,
    out_md: str = "",
    out_json: str = "",
) -> dict[str, Any]:
    """Build a focused context pack for one parallel `fix` shard owning a disjoint set of files."""
    shard_id = str(shard.get("id", "shard")).strip()
    owned_files = [strip_dot_slash(str(f).strip()) for f in (shard.get("files") or []) if str(f).strip()]
    contract = str(shard.get("contract", "")).strip()
    out_md = out_md or f"context-pack-fix-{shard_id}.md"
    out_json = out_json or f"context-pack-fix-{shard_id}.json"

    scope = store.read_json("scope.json")
    plan_for_shard = [
        site
        for site in (scope.get("fix_plan") or [])
        if isinstance(site, dict) and strip_dot_slash(str(site.get("file", ""))) in set(owned_files)
    ]
    change_text = "\n".join(str(s.get("change", "")) for s in plan_for_shard)
    checklists = match_domain_checklists(cfg.checklists_root, owned_files, diff_text=change_text)

    sibling_lines = [
        f"- `{s.get('id')}` owns: {', '.join(f'`{strip_dot_slash(str(f))}`' for f in (s.get('files') or []))} — DO NOT edit these files"
        for s in all_shards
        if str(s.get("id", "")).strip() != shard_id
    ]

    md_lines = [
        f"# Parallel Fix Shard Pack: {state.ticket} / `{shard_id}`",
        "",
        f"> You own ONLY shard `{shard_id}`. Edit ONLY your owned files below so parallel shards never collide.",
        "",
        f"- **Base**: `{state.base_sha[:12]}`",
        f"- **Owned Files ({len(owned_files)})**: {', '.join(f'`{f}`' for f in owned_files)}",
    ]
    if contract:
        md_lines.extend(["", "## Shared Interface Contract", contract])
    if sibling_lines:
        md_lines.extend(["", "## Sibling Shard Boundaries (Read-Only)", *sibling_lines])
    if plan_for_shard:
        md_lines.extend(["", "## Planned Changes for This Shard"])
        for site in plan_for_shard:
            loc = (
                f"{site.get('file')} (new file)"
                if site.get("new_file")
                else f"{site.get('file')}:{site.get('line', '')}"
            )
            md_lines.append(f"- `{loc}`: {site.get('change', '')}")
    if checklists:
        md_lines.extend(["", "## Matched Domain Checklists"])
        for cl in checklists:
            md_lines.extend([f"### `{cl['file']}`", cl["body"], ""])

    store.path(out_md).write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    payload: dict[str, Any] = {
        "ticket": state.ticket,
        "shard_id": shard_id,
        "generated_at": utc_now(),
        "owned_files": owned_files,
        "contract": contract,
        "checklists": [c["file"] for c in checklists],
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
                "title": _finding_summary_text(f)[:100],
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


def facts_entry(store: TicketStore, cfg: FixctlConfig) -> str:
    """Bound the initial read, keeping the authoritative facts and their line numbers intact."""
    source = store.path("facts.md")
    if not source.is_file():
        return "facts.md"
    content = source.read_bytes()
    lines = content.decode(errors="replace").splitlines()
    if len(content) <= cfg.governance.facts_max_bytes and len(lines) <= cfg.governance.facts_max_lines:
        return "facts.md"
    index = store.path("facts-index.md")
    preview = [f"Excerpt of facts.md ({len(lines)} lines). Read original ranges as needed."]
    for n, line in enumerate(lines, 1):
        if line.strip():
            preview.append(f"L{n} {line[:120]}")
        if len(preview) >= 15:
            break
    try:
        index.write_text("\n".join(preview) + "\n", encoding="utf-8")
    except OSError:
        return "facts.md"
    return index.name


def proof_summary(store: TicketStore, *, ac: str | None, failed: bool) -> list[dict[str, Any]]:
    """Expose short per-AC observations. A defect failing on base is expected."""
    from fixctl.core.acceptance import evaluate_rows, load_acs

    items, _ = load_acs(store)
    record = store.read_json("verify.json")
    base, fix = record.get("base") or {}, record.get("fix") or {}
    observations = []
    for row in evaluate_rows(items, base.get("acs", {}), fix.get("acs", {})):
        if (ac and ac != row.ac.id) or (failed and row.met):
            continue
        detail = (fix.get("acs", {}).get(row.ac.id) or {}).get("detail", "")
        observations.append(
            {
                "ac": row.ac.id,
                "kind": row.ac.kind,
                "base": row.base_status,
                "fix": row.fix_status,
                "met": row.met,
                "detail": str(detail)[:180],
                "logs": [side["log"] for side in (base, fix) if side.get("log")],
            }
        )
    return observations


def current_failures(store: TicketStore, state: TicketState) -> list[str]:
    """Collate same-head CI and local failures without waiting for new results."""
    notes = []
    ci = store.read_json("ci.json")
    if ci.get("head_sha") == state.head_sha and ci.get("status") == "fail":
        names = [
            str(check.get("name", ""))[:100]
            for check in ci.get("checks", [])
            if isinstance(check, dict)
            and check.get("conclusion") in ("failure", "error", "timed_out", "cancelled")
        ]
        notes.append("CI failed (ci.json): " + ", ".join(names[:12]))
    for filename in ("related.json", "test-quality.json"):
        data = store.read_json(filename)
        if data.get("head_sha") == state.head_sha and data.get("passed") is False:
            notes.append(f"Check failed. Inspect {filename}.")
    return notes
