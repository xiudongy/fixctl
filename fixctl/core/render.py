"""Deterministic PR description and issue comment renderer with mandatory privacy scan."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fixctl.core.config import FixctlConfig
from fixctl.core.decision import Decision, live_state
from fixctl.core.label import compute_label
from fixctl.core.privacy import load_local_secrets, scan_privacy
from fixctl.core.publish import blocking_unaccepted_items
from fixctl.core.state import TicketState, TicketStore, utc_now


class PrivacyBlockedError(RuntimeError):
    def __init__(self, categories: list[str], target: str) -> None:
        self.categories = categories
        self.target = target
        super().__init__(
            f"Privacy check refused rendering {target}: matched secret categories {', '.join(categories)}"
        )


def _secret_dirs(cfg: FixctlConfig) -> list[Path]:
    dirs: list[Path] = []
    for pkg in cfg.packages:
        p = pkg.resolve_path(cfg.repo_root)
        if p != cfg.repo_root:
            dirs.append(p)
    return dirs


def _extract_github_issue_num(issue_ref: str, ticket: str) -> str:
    for candidate in (issue_ref, ticket):
        if not candidate:
            continue
        m_url = re.search(r"/issues/(\d+)(?:[/?#]|$)", candidate)
        if m_url:
            return m_url.group(1)
        m_gh = re.match(r"^(?:GH-|#)?(\d+)$", candidate.strip(), re.I)
        if m_gh:
            return m_gh.group(1)
    return ""


def render_ticket_outputs(
    store: TicketStore,
    cfg: FixctlConfig,
    *,
    state: TicketState | None = None,
    decision: Decision | None = None,
) -> dict[str, Any]:
    """Render deterministic `render/pr_body.md`, `render/issue_comment.md`, and `render/manifest.json`."""
    state = state or live_state(store)
    report = compute_label(store, state, cfg, decision=decision)
    diag = store.read_json("diagnosis.json")
    risk = store.read_json("risk.json")
    related = store.read_json("related.json")
    summary = store.read_json("summary.json")

    closes_issue = ""
    if (
        state.conclusion is None
        and cfg.tracker.provider == "github"
        and cfg.tracker.close_issue_on_merge
        and report.label == "Fixed"
        and not blocking_unaccepted_items(report, ignore_ci_pending=True)
    ):
        num = _extract_github_issue_num(state.issue_ref, state.ticket)
        if num:
            closes_issue = f"#{num}"

    lines: list[str] = [
        f"## {state.ticket}: {state.title or 'Bugfix'}",
        "",
        *([f"Closes {closes_issue}", ""] if closes_issue else []),
        f"**Verdict:** `{report.label}`"
        + (f" · **Head:** `{state.head_sha[:10]}`" if state.conclusion is None and state.head_sha else ""),
        "",
    ]

    if state.active_revision:
        rev = state.active_revision
        lines.extend(
            [
                f"> **Incremental Revision `{rev.get('id')}`** ("
                f"source=`{rev.get('source')}`): {rev.get('summary', '')}",
                "",
            ]
        )

    raw_fwd = diag.get("first_wrong_decision")
    fwd: dict[str, Any] = raw_fwd if isinstance(raw_fwd, dict) else {}
    if fwd:
        cite = f"{fwd.get('file', '')}:{fwd.get('line', '')}@{str(fwd.get('sha', state.base_sha))[:10]}"
        lines.extend(
            [
                "### Root Cause",
                f"- **First wrong decision:** `{cite}` — {fwd.get('why', '')}",
            ]
        )
        for ev in (diag.get("evidence") or [])[:5]:
            lines.append(f"- **Evidence:** {ev}")
        lines.append("")

    if report.ac_rows:
        version = state.facts.get("oracle_version", 1)
        if version > 1:
            lines.append(f"Oracle v{version}. Prior observations are superseded and excluded from these results.")
        lines.extend(
            [
                "### Verification Evidence (`base` vs `fix`)",
                "",
                "| AC | Kind | Level | Base | Fix | Result |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for row in report.ac_rows:
            mark = "PASS" if row.met else "UNMET"
            if row.gaps:
                mark += " — " + ", ".join(row.gaps)
            extra = f" (injected: {row.ac.injected})" if row.ac.injected else ""
            lines.append(
                f"| `{row.ac.id}` | {row.ac.kind} | {row.measured_level} | `{row.base_status}` | `{row.fix_status}` | **{mark}**{extra} |"
            )
        lines.append("")

    if report.criteria:
        lines.append("### Gate Criteria")
        for key, ok in report.criteria.items():
            box = "x" if ok else " "
            lines.append(f"- [{box}] `{key}`")
        lines.append("")

    if risk and state.conclusion is None:
        lines.append("### Diff & Regression Scope")
        lines.append(
            f"- Production diff: **{len(risk.get('prod_files', []))}** file(s), "
            f"**+{risk.get('prod_lines_added', 0)} / -{risk.get('prod_lines_deleted', 0)}** lines"
        )
        pkgs = risk.get("affected_packages") or []
        if pkgs:
            lines.append(f"- Affected packages: {', '.join(f'`{p}`' for p in pkgs)}")
        if risk.get("risk_hits"):
            lines.append(f"- Risk triggers: {', '.join(f'`{k}`' for k in sorted(risk['risk_hits']))}")
        if related:
            lines.append(f"- Related regression check: `{'PASS' if related.get('passed') else 'FAIL'}`")
        lines.append("")

    if report.not_verified or report.open_points:
        lines.append("### Not Verified / Open Points")
        for nv_id, text in sorted(report.not_verified.items()):
            tag = " *(accepted)*" if nv_id in report.accepted_items else ""
            lines.append(f"- `{nv_id}`: {text}{tag}")
        for op_id, text in sorted(report.open_points.items()):
            tag = " *(accepted)*" if op_id in report.accepted_items else ""
            lines.append(f"- `{op_id}`: {text}{tag}")
        lines.append("")

    if report.unaccepted_blockers:
        prefix = cfg.channel.human_command_prefix
        lines.append("### Human Action Commands")
        lines.append("```text")
        for item in report.unaccepted_blockers:
            lines.append(f"{prefix} accept {item}: <reason>")
        lines.append("```")
        lines.append("")

    if summary.get("notes"):
        lines.extend(["### Notes", str(summary["notes"]), ""])

    lines.append("---")
    lines.append("*Generated deterministically by `fixctl` from verified gate records.*")

    pr_body = "\n".join(lines) + "\n"
    if state.conclusion is not None:
        issue_comment = (
            f"### `fixctl` Triage Conclusion · {state.ticket}\n\n"
            f"- **Verdict:** `{report.label}` (`non-code` — no code change)\n"
        )
        if summary.get("notes"):
            issue_comment += f"- **Summary:** {summary['notes']}\n"
    else:
        issue_comment = (
            f"### `fixctl` Verification Update · {state.ticket}\n\n"
            f"- **Verdict:** `{report.label}`\n"
            f"- **Branch:** `{state.branch}` (`{state.head_sha[:10] if state.head_sha else 'n/a'}`)\n"
            f"- **Criteria met:** {sum(1 for v in report.criteria.values() if v)}/{len(report.criteria)}\n"
        )
        if report.unaccepted_blockers:
            issue_comment += (
                f"- **Items needing human acceptance:** "
                f"{', '.join(f'`{i}`' for i in report.unaccepted_blockers)}\n"
            )

    terms = load_local_secrets(cfg.repo_root, cfg.privacy.secret_env_files, extra_dirs=_secret_dirs(cfg))
    for name, content in (("render/pr_body.md", pr_body), ("render/issue_comment.md", issue_comment)):
        hits = scan_privacy(content, terms, cfg.privacy.extra_patterns)
        if hits:
            raise PrivacyBlockedError(hits, name)

    render_dir = store.path("render")
    render_dir.mkdir(parents=True, exist_ok=True)
    (render_dir / "pr_body.md").write_text(pr_body, encoding="utf-8")
    (render_dir / "issue_comment.md").write_text(issue_comment, encoding="utf-8")

    manifest = {
        "ticket": state.ticket,
        "head_sha": state.head_sha,
        "rendered_at": utc_now(),
        "label": report.label,
        "closes_issue": closes_issue,
        "files": ["render/pr_body.md", "render/issue_comment.md"],
        "privacy_checked": True,
    }
    store.write_json("render/manifest.json", manifest)
    return manifest


def render_partial_draft(store: TicketStore, state: TicketState, cfg: FixctlConfig) -> tuple[str, str]:
    """Use a separate, small template without automatic issue-closing directives."""
    stop = state.stopped or {}
    title = f"[Draft] {state.ticket} — review requested"
    lines = [
        "**Partly fixed. Review only. Delivery gates remain open.**",
        f"Head `{state.head_sha}` ·  {stop.get('reason')}",
        str(stop.get("detail") or "A decision is required."),
        "### Findings on this commit",
    ]
    current = [
        r
        for r in state.reviews
        if r.head == state.head_sha and r.kind != "plan" and r.round > state.facts.get("superseded_round", 0)
    ]
    for review in current:
        data = store.read_json(review.file)
        lines.append(f"- {review.id} — {data.get('verdict', 'pending')}")
        for item in data.get("findings", []):
            lines.append(
                f"  - {item.get('id')} ({item.get('severity')}) {item.get('title') or item.get('detail') or item.get('summary') or item.get('message') or item.get('description', '')}"
            )
    if not current:
        lines.append("Review pending.")
    report = compute_label(store, state, cfg)
    lines.extend(f"- {k} — {v}" for k, v in {**report.not_verified, **report.open_points}.items())
    lines.extend(f"- Unaccepted blocker — {k}" for k in report.unaccepted_blockers)
    lines.append(f"### Observations for Oracle v{state.facts.get('oracle_version', 1)}")
    lines.extend(
        f"- {r.ac.id} ({r.ac.kind}) — base {r.base_status}, fix {r.fix_status} " + ", ".join(r.gaps)
        for r in report.ac_rows
    )
    body = "\n\n".join(lines)
    body = re.sub(
        r"(?i)\b(close[sd]?|fix(?:es|ed)?|resolve[sd]?)\b(?=:?\s+(?:[\w.-]+/[\w.-]+)?#\d+|:?\s+https://github\.com/)",
        r"`\1`",
        body,
    )
    terms = load_local_secrets(cfg.repo_root, cfg.privacy.secret_env_files, extra_dirs=_secret_dirs(cfg))
    if hits := scan_privacy(title + "\n" + body, terms, cfg.privacy.extra_patterns):
        raise PrivacyBlockedError(hits, "partial draft")
    return title, body
