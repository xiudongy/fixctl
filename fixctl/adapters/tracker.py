"""Tracker, Forge, and Human Channel adapters (GitHub first-class, Local offline, Linear extension stub)."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fixctl.adapters.protocols import (
    ChannelAdapter,
    CiReport,
    CommentReceipt,
    DraftForgeAdapter,
    HumanCommand,
    HumanComment,
    IssueInfo,
    MergeResult,
    PullRequestInfo,
    TrackerAdapter,
)
from fixctl.core.config import FixctlConfig
from fixctl.core.git_ops import detect_remote_user, run_git
from fixctl.core.state import normalize_ticket_id


def resolve_gh_env(cfg: FixctlConfig) -> dict[str, str] | None:
    """Resolve `GH_TOKEN` for the configured or remote-matched `gh` user without logging secrets."""
    if os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"):
        return None
    gh_user = (cfg.forge.gh_user or cfg.tracker.gh_user or detect_remote_user(cfg.repo_root)).strip()
    if not gh_user:
        return None
    try:
        proc = subprocess.run(
            ["gh", "auth", "token", "--user", gh_user],
            cwd=str(cfg.repo_root),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=10.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    token = proc.stdout.strip()
    if proc.returncode != 0 or not token:
        return None
    return {
        **os.environ,
        "GH_TOKEN": token,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": "!gh auth git-credential",
    }


def _run_gh(args: list[str], cwd: Path, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
    )


def _run_gh_cfg(cfg: FixctlConfig, args: list[str], timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    env = resolve_gh_env(cfg)
    if env is None:
        return _run_gh(args, cfg.repo_root, timeout)
    return subprocess.run(
        ["gh", *args],
        cwd=str(cfg.repo_root),
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
    )


def _gh_issue_number(ticket_ref: str) -> str:
    # Match `/issues/<num>` FIRST so URLs with `#issuecomment-<id>` extract the issue number, not comment ID
    m_url = re.search(r"/issues/(\d+)(?:[/?#]|$)", ticket_ref)
    if m_url:
        return m_url.group(1)
    m_num = re.search(r"(\d+)$", ticket_ref.strip())
    if m_num:
        return m_num.group(1)
    raise ValueError(f"Cannot extract GitHub issue number from {ticket_ref!r}")


class LocalTracker:
    """Offline / air-gapped / test tracker storing comments locally in the ticket directory."""

    def __init__(self, cfg: FixctlConfig) -> None:
        self.cfg = cfg

    def fetch_issue(self, ticket_ref: str) -> IssueInfo:
        tid = normalize_ticket_id(ticket_ref)
        return IssueInfo(ticket=tid, title=f"Local ticket {tid}", body="", url=f"local://{tid}")

    def post_comment(self, ticket_ref: str, body: str) -> CommentReceipt:
        tid = normalize_ticket_id(ticket_ref)
        out = self.cfg.tickets_root / tid / "render" / "posted-comment.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(body, encoding="utf-8")
        return CommentReceipt(url=f"file://{out}", id="local-1")

    def close_issue(self, ticket_ref: str, *, reason: str = "completed") -> None:
        tid = normalize_ticket_id(ticket_ref)
        out = self.cfg.tickets_root / tid / "render" / "closed-issue.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"ticket": tid, "reason": reason}, indent=2) + "\n", encoding="utf-8")


class GitHubTracker:
    """First-class GitHub Issues adapter using `gh` CLI."""

    def __init__(self, cfg: FixctlConfig) -> None:
        self.cfg = cfg
        self.repo = cfg.tracker.repo

    def _repo_args(self) -> list[str]:
        return ["-R", self.repo] if self.repo else []

    def fetch_issue(self, ticket_ref: str) -> IssueInfo:
        num = _gh_issue_number(ticket_ref)
        proc = _run_gh_cfg(
            self.cfg,
            ["issue", "view", num, *self._repo_args(), "--json", "number,title,body,url,labels,state"],
        )
        if proc.returncode != 0:
            raise RuntimeError(f"gh issue view #{num} failed: {proc.stderr.strip()}")
        data = json.loads(proc.stdout)
        labels = tuple(str(lb.get("name", "")) for lb in data.get("labels", []) if isinstance(lb, dict))
        return IssueInfo(
            ticket=f"GH-{data.get('number', num)}",
            title=str(data.get("title", "")),
            body=str(data.get("body", "")),
            url=str(data.get("url", "")),
            labels=labels,
            state=str(data.get("state", "open")).lower(),
        )

    def post_comment(self, ticket_ref: str, body: str) -> CommentReceipt:
        num = _gh_issue_number(ticket_ref)
        proc = _run_gh_cfg(
            self.cfg,
            ["issue", "comment", num, *self._repo_args(), "--body", body],
        )
        if proc.returncode != 0:
            raise RuntimeError(f"gh issue comment #{num} failed: {proc.stderr.strip()}")
        return CommentReceipt(url=proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "")

    def close_issue(self, ticket_ref: str, *, reason: str = "completed") -> None:
        num = _gh_issue_number(ticket_ref)
        gh_reason = "completed" if reason == "completed" else "not planned"
        proc = _run_gh_cfg(
            self.cfg,
            ["issue", "close", num, *self._repo_args(), "--reason", gh_reason],
        )
        if proc.returncode != 0:
            raise RuntimeError(f"gh issue close #{num} failed: {proc.stderr.strip()}")


class LinearTracker:
    """Extension stub reserving the exact TrackerAdapter contract for Linear."""

    def __init__(self, cfg: FixctlConfig) -> None:
        self.cfg = cfg

    def fetch_issue(self, ticket_ref: str) -> IssueInfo:
        raise NotImplementedError(
            "Linear tracker plugin is not installed yet. Configure `tracker.provider = 'github'` or `'local'`, "
            "or implement `TrackerAdapter`."
        )

    def post_comment(self, ticket_ref: str, body: str) -> CommentReceipt:
        raise NotImplementedError("Linear tracker plugin is not installed yet.")

    def close_issue(self, ticket_ref: str, *, reason: str = "completed") -> None:
        raise NotImplementedError("Linear tracker plugin is not installed yet.")


class LocalForge:
    """Offline / test forge simulating PR creation and local CI status."""

    def __init__(self, cfg: FixctlConfig) -> None:
        self.cfg = cfg

    def push_branch(self, worktree: Path, branch: str) -> None:
        return None

    def current_pr(self, branch: str) -> PullRequestInfo | None:
        return None

    def review_draft(
        self, worktree: Path, branch: str, head: str, base: str, title: str, body: str
    ) -> PullRequestInfo:
        return self.create_or_update_pr(branch, base, title, body, draft=True)

    def find_duplicate_prs(self, ticket: str, branch: str) -> list[dict[str, Any]]:
        _ = (ticket, branch)
        return []

    def create_or_update_pr(
        self,
        branch: str,
        base: str,
        title: str,
        body: str,
        *,
        draft: bool = True,
    ) -> PullRequestInfo:
        return PullRequestInfo(number=1, url=f"local://pr/{branch}", branch=branch, draft=draft)

    def mark_pr_ready(self, pr_number: int) -> None:
        return None

    def merge_pr(
        self,
        pr_number: int,
        *,
        method: str = "squash",
        delete_branch: bool = True,
        auto: bool = False,
    ) -> MergeResult:
        _ = (pr_number, method, delete_branch)
        return MergeResult(
            action="auto_merge_enabled" if auto else "merged",
            merged=not auto,
            detail="local forge simulation",
        )

    def read_ci(self, head_sha: str) -> CiReport:
        return CiReport(head_sha=head_sha, status="local_skipped", checks=())


class GitHubForge:
    """First-class GitHub Pull Requests + Actions CI adapter using `gh` CLI."""

    def __init__(self, cfg: FixctlConfig) -> None:
        self.cfg = cfg
        self.repo = cfg.forge.repo or cfg.tracker.repo

    def _repo_args(self) -> list[str]:
        return ["-R", self.repo] if self.repo else []

    def push_branch(self, worktree: Path, branch: str) -> None:
        env = resolve_gh_env(self.cfg)
        if env is not None:
            proc = subprocess.run(
                ["git", "-c", "core.quotePath=false", "-C", str(worktree), "push", "-u", "origin", branch],
                env=env,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=120.0,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"git push origin {branch} failed: {proc.stderr.strip()}")
            return
        res = run_git(worktree, "push", "-u", "origin", branch, timeout=120)
        if res.code != 0:
            raise RuntimeError(f"git push origin {branch} failed: {res.stderr.strip()}")

    def find_duplicate_prs(self, ticket: str, branch: str) -> list[dict[str, Any]]:
        """Check for existing open PRs matching `branch` or referencing `ticket` (prevents multi-session collisions)."""
        seen: dict[int, dict[str, Any]] = {}
        queries: list[list[str]] = []
        if branch:
            queries.append(
                ["pr", "list", *self._repo_args(), "--state", "open", "--head", branch, "--json", "number,url,title,headRefName"]
            )
        m_num = re.search(r"(\d+)$", ticket.strip())
        if m_num:
            num = m_num.group(1)
            queries.append(
                ["pr", "list", *self._repo_args(), "--state", "open", "--search", f"#{num}", "--limit", "5", "--json", "number,url,title,headRefName"]
            )
        for q in queries:
            try:
                proc = _run_gh_cfg(self.cfg, q, timeout=15.0)
                if proc.returncode != 0:
                    continue
                for pr in json.loads(proc.stdout or "[]"):
                    if not isinstance(pr, dict) or not pr.get("number"):
                        continue
                    num_id = int(pr["number"])
                    if num_id not in seen:
                        seen[num_id] = {
                            "number": num_id,
                            "url": str(pr.get("url", "")),
                            "title": str(pr.get("title", "")),
                            "branch": str(pr.get("headRefName", "")),
                        }
            except (OSError, subprocess.SubprocessError, ValueError):
                continue
        return list(seen.values())

    def _check_draft(
        self, branch: str, base: str, head: str = "", *, required: bool = False
    ) -> PullRequestInfo | None:
        proc = _run_gh_cfg(
            self.cfg,
            [
                "pr",
                "list",
                *self._repo_args(),
                "--head",
                branch,
                "--state",
                "open",
                "--json",
                "number,url,isDraft,isCrossRepository,baseRefName,headRefOid,autoMergeRequest",
            ],
        )
        if proc.returncode:
            raise RuntimeError("Unable to verify the existing PR for a partial draft")
        rows = json.loads(proc.stdout)
        if rows == [] and not required:
            return None
        if not isinstance(rows, list) or len(rows) != 1:
            raise RuntimeError("Expected one open draft on this branch")
        pr = rows[0]
        if (
            pr.get("isDraft") is not True
            or pr.get("isCrossRepository") is not False
            or pr.get("autoMergeRequest") is not None
            or pr.get("baseRefName") != base
            or (head and pr.get("headRefOid") != head)
        ):
            raise RuntimeError("Refusing a ready, auto-merging or mismatched PR")
        return PullRequestInfo(int(pr["number"]), pr["url"], branch)

    def review_draft(
        self, worktree: Path, branch: str, head: str, base: str, title: str, body: str
    ) -> PullRequestInfo:
        # gh -R and Git must address the same repository, including a configured pushurl.
        for flags in ((), ("--push",)):
            result = run_git(worktree, "remote", "get-url", *flags, "--all", "origin")
            match = re.fullmatch(
                r"(?:https://(?:[\w.-]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
                r"([\w.-]+/[\w.-]+?)(?:\.git)?",
                result.stdout.strip(),
                re.I,
            )
            if result.code or not match or match[1].lower() != self.repo.lower():
                raise RuntimeError("Draft requires a single origin matching the configured GitHub repository")
        self._check_draft(branch, base)
        proc = subprocess.run(
            ["git", "-C", str(worktree), "push", "origin", f"{head}:refs/heads/{branch}"],
            env=resolve_gh_env(self.cfg),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
        )
        if proc.returncode:
            raise RuntimeError(f"Draft branch push failed: {proc.stderr.strip()}")
        current = self._check_draft(branch, base, head)
        action = (
            ["edit", str(current.number)]
            if current
            else ["create", "--draft", "--head", branch, "--base", base]
        )
        result = _run_gh_cfg(self.cfg, ["pr", *action, *self._repo_args(), "--title", title, "--body", body])
        if result.returncode:
            raise RuntimeError(f"Draft PR failed: {result.stderr.strip()}")
        confirmed = self._check_draft(branch, base, head, required=True)
        if confirmed is None:
            raise RuntimeError("Could not confirm partial draft")
        return confirmed

    def current_pr(self, branch: str) -> PullRequestInfo | None:
        proc = _run_gh_cfg(
            self.cfg,
            ["pr", "list", *self._repo_args(), "--head", branch, "--json", "number,url,isDraft,state"],
        )
        if proc.returncode != 0:
            return None
        items = json.loads(proc.stdout or "[]")
        if not items:
            return None
        pr = items[0]
        return PullRequestInfo(
            number=int(pr["number"]),
            url=str(pr["url"]),
            branch=branch,
            draft=bool(pr.get("isDraft", False)),
            state=str(pr.get("state", "open")).lower(),
        )

    def create_or_update_pr(
        self,
        branch: str,
        base: str,
        title: str,
        body: str,
        *,
        draft: bool = True,
    ) -> PullRequestInfo:
        existing = self.current_pr(branch)
        if existing is not None:
            proc = _run_gh_cfg(
                self.cfg,
                ["pr", "edit", str(existing.number), *self._repo_args(), "--title", title, "--body", body],
            )
            if proc.returncode != 0:
                raise RuntimeError(f"gh pr edit #{existing.number} failed: {proc.stderr.strip()}")
            return existing

        args = [
            "pr",
            "create",
            *self._repo_args(),
            "--head",
            branch,
            "--base",
            base,
            "--title",
            title,
            "--body",
            body,
        ]
        if draft:
            args.append("--draft")
        proc = _run_gh_cfg(self.cfg, args)
        if proc.returncode != 0:
            raise RuntimeError(f"gh pr create failed: {proc.stderr.strip()}")
        created = self.current_pr(branch)
        if created is not None:
            return created
        url = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
        m_pr = re.search(r"/pull/(\d+)(?:[/?#]|$)", url)
        fallback_num = int(m_pr.group(1)) if m_pr else 0
        return PullRequestInfo(number=fallback_num, url=url, branch=branch, draft=draft)

    def mark_pr_ready(self, pr_number: int) -> None:
        if pr_number <= 0:
            return
        proc = _run_gh_cfg(self.cfg, ["pr", "ready", str(pr_number), *self._repo_args()])
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).strip()
            if "not a draft" not in msg.lower():
                raise RuntimeError(f"gh pr ready #{pr_number} failed: {msg}")

    def merge_pr(
        self,
        pr_number: int,
        *,
        method: str = "squash",
        delete_branch: bool = True,
        auto: bool = False,
    ) -> MergeResult:
        if pr_number <= 0:
            return MergeResult(action="failed", merged=False, detail="missing PR number")
        flag = {"squash": "--squash", "merge": "--merge", "rebase": "--rebase"}.get(method, "--squash")
        args = ["pr", "merge", str(pr_number), *self._repo_args(), flag]
        if delete_branch:
            args.append("--delete-branch")
        if auto:
            args.append("--auto")
        proc = _run_gh_cfg(self.cfg, args, timeout=60.0)
        if proc.returncode != 0:
            return MergeResult(
                action="failed",
                merged=False,
                detail=(proc.stderr or proc.stdout).strip()[:400],
            )
        return MergeResult(
            action="auto_merge_enabled" if auto else "merged",
            merged=not auto,
            detail=proc.stdout.strip()[:400],
        )

    def read_ci(self, head_sha: str) -> CiReport:
        if not self.repo:
            return CiReport(head_sha=head_sha, status="local_skipped", checks=())
        proc = _run_gh_cfg(self.cfg, ["api", f"repos/{self.repo}/commits/{head_sha}/check-runs"])
        if proc.returncode != 0:
            return CiReport(head_sha=head_sha, status="pending", checks=())
        data = json.loads(proc.stdout or "{}")
        runs = data.get("check_runs", []) if isinstance(data, dict) else []

        # Also query legacy Commit Statuses API for external CI systems
        st_proc = _run_gh_cfg(self.cfg, ["api", f"repos/{self.repo}/commits/{head_sha}/status"])
        st_data = json.loads(st_proc.stdout or "{}") if st_proc.returncode == 0 else {}
        statuses = st_data.get("statuses", []) if isinstance(st_data, dict) else []

        if not runs and not statuses:
            # Immediately after push, Actions check runs may not be queued yet — never report premature pass
            return CiReport(head_sha=head_sha, status="pending", checks=())

        checks: list[dict[str, Any]] = []
        any_fail = False
        any_pending = False
        for r in runs:
            if not isinstance(r, dict):
                continue
            st = str(r.get("status", "")).lower()
            conc = str(r.get("conclusion", "") or "").lower()
            checks.append({"name": r.get("name", ""), "status": st, "conclusion": conc})
            if st != "completed":
                any_pending = True
            elif conc not in ("success", "neutral", "skipped"):
                any_fail = True
        for s in statuses:
            if not isinstance(s, dict):
                continue
            st = str(s.get("state", "")).lower()
            checks.append(
                {
                    "name": s.get("context", ""),
                    "status": "completed" if st != "pending" else "in_progress",
                    "conclusion": st,
                }
            )
            if st == "pending":
                any_pending = True
            elif st in ("failure", "error"):
                any_fail = True

        status = "fail" if any_fail else ("pending" if any_pending else "pass")
        return CiReport(head_sha=head_sha, status=status, checks=tuple(checks))


class GitHubCommentChannel:
    """Parses structured human governance commands from PR/issue comments (`/fixctl accept|decide|revise|redo`)."""

    def __init__(self, cfg: FixctlConfig) -> None:
        self.cfg = cfg

    def fetch_comment(self, ref: str) -> HumanComment:
        if ref.startswith("file://"):
            if self.cfg.tracker.provider != "local":
                raise PermissionError(
                    "Local file:// comment refs are refused when tracker.provider != 'local' (anti-spoofing guardrail)."
                )
            p = Path(ref.removeprefix("file://"))
            data = json.loads(p.read_text(encoding="utf-8"))
            return HumanComment(ref=ref, author=str(data.get("author", "")), body=str(data.get("body", "")))

        m = re.search(r"issuecomment-(\d+)", ref)
        if not m or not self.cfg.tracker.repo:
            raise ValueError(f"Unsupported or unreadable comment reference: {ref!r}")
        cid = m.group(1)
        proc = _run_gh(["api", f"repos/{self.cfg.tracker.repo}/issues/comments/{cid}"], self.cfg.repo_root)
        if proc.returncode != 0:
            raise RuntimeError(f"Failed to fetch GitHub comment {cid}: {proc.stderr.strip()}")
        data = json.loads(proc.stdout)
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        if str(user.get("type", "")).lower() != "user":
            raise PermissionError("Comment author is not a human GitHub User account")
        assoc = str(data.get("author_association", "")).upper()
        if self.cfg.channel.allowed_associations and assoc not in self.cfg.channel.allowed_associations:
            raise PermissionError(
                f"Comment author association {assoc!r} is not in allowed_associations {self.cfg.channel.allowed_associations}"
            )
        return HumanComment(ref=ref, author=str(user.get("login", "")), body=str(data.get("body", "")))

    def parse_commands(self, body: str, prefix: str = "/fixctl") -> list[HumanCommand]:
        """Strictly require the configured prefix (`/fixctl `) and ignore fenced code blocks and blockquotes."""
        cmds: list[HumanCommand] = []
        esc = re.escape(prefix.strip())
        in_fence = False

        for raw in body.splitlines():
            stripped = raw.strip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = not in_fence
                continue
            if in_fence or not stripped or stripped.startswith(">"):
                continue

            m_pref = re.match(rf"^{esc}\s+(.+)$", stripped)
            if not m_pref:
                continue
            rest = m_pref.group(1).strip()

            m_accept = re.match(r"^accept\s+([^:]+):\s*(.+)$", rest, re.I)
            if m_accept:
                raw_target = m_accept.group(1).strip()
                # Strip optional leading ticket prefix (`/fixctl accept GH-421 AC-2: ...` -> `AC-2`)
                # without ever stripping `AC-\d+` / `NV-\d+` acceptance items like `AC-1 injected`.
                m_pref_ticket = re.match(
                    r"^(?!(?:AC|NV)-\d+\b)(?:#\d+|[A-Z]{2,10}-\d+)\s+(.+)$", raw_target, re.I
                )
                norm_target = m_pref_ticket.group(1).strip() if m_pref_ticket else raw_target
                cmds.append(
                    HumanCommand(
                        kind="accept", target=norm_target, reason=m_accept.group(2).strip()
                    )
                )
                continue

            m_decide = re.match(
                r"^decide\s+(AC-\d+)\s+(unproven|not_on_page)\s+(yes|no):\s*(.+)$", rest, re.I
            )
            if m_decide:
                cmds.append(
                    HumanCommand(
                        kind="decide",
                        target=m_decide.group(1).upper(),
                        reason=m_decide.group(4).strip(),
                        options={
                            "limit": m_decide.group(2).lower(),
                            "reachable": m_decide.group(3).lower() == "yes",
                        },
                    )
                )
                continue

            m_revise = re.match(
                r"^revise(?:\s+(lite|unit|proof|full))?(?:\s+(--no-proof))?(?:\s+(--no-ai-review))?:\s*(.+)$",
                rest,
                re.I,
            )
            if m_revise:
                cmds.append(
                    HumanCommand(
                        kind="revise",
                        target=(m_revise.group(1) or "proof").lower(),
                        reason=m_revise.group(4).strip(),
                        options={
                            "no_proof": bool(m_revise.group(2)),
                            "no_ai_review": bool(m_revise.group(3)),
                        },
                    )
                )
                continue

            m_redo = re.match(r"^redo\s+(repro|diagnose|scope|fix|review|verify|publish)\b", rest, re.I)
            if m_redo:
                cmds.append(
                    HumanCommand(kind="redo", target=m_redo.group(1).lower(), reason="human requested redo")
                )
        return cmds

    def is_human_author(self, author: str, agent_accounts: Sequence[str]) -> bool:
        clean = author.strip().lower()
        if not clean:
            return False
        if clean.endswith("[bot]") or clean.endswith("-bot"):
            return False
        blocked = {a.strip().lower() for a in agent_accounts if a.strip()}
        return clean not in blocked


def get_tracker(cfg: FixctlConfig) -> TrackerAdapter:
    prov = cfg.tracker.provider.lower()
    if prov == "github":
        return GitHubTracker(cfg)
    if prov == "local":
        return LocalTracker(cfg)
    if prov == "linear":
        return LinearTracker(cfg)
    raise ValueError(f"Unknown tracker provider: {prov!r}")


def get_forge(cfg: FixctlConfig) -> DraftForgeAdapter:
    prov = cfg.forge.provider.lower()
    if prov == "github":
        return GitHubForge(cfg)
    if prov == "local":
        return LocalForge(cfg)
    raise ValueError(f"Unknown forge provider: {prov!r}")


def get_channel(cfg: FixctlConfig) -> ChannelAdapter:
    return GitHubCommentChannel(cfg)
