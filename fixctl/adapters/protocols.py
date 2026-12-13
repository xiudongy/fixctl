"""Stable Protocol interfaces separating the fixctl kernel from external platforms."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class IssueInfo:
    ticket: str
    title: str
    body: str = ""
    url: str = ""
    labels: tuple[str, ...] = ()
    state: str = "open"


@dataclass(frozen=True)
class CommentReceipt:
    url: str
    id: str = ""


@dataclass(frozen=True)
class PullRequestInfo:
    number: int
    url: str
    branch: str
    draft: bool = True
    state: str = "open"


@dataclass(frozen=True)
class CiReport:
    head_sha: str
    status: str  # "pass" | "fail" | "pending" | "local_skipped"
    checks: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class MergeResult:
    action: str  # "merged" | "auto_merge_enabled" | "failed"
    merged: bool = False
    detail: str = ""


@dataclass(frozen=True)
class HumanCommand:
    kind: str  # "accept" | "decide" | "revise" | "redo"
    target: str
    reason: str
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HumanComment:
    ref: str
    author: str
    body: str


class TrackerAdapter(Protocol):
    def fetch_issue(self, ticket_ref: str) -> IssueInfo: ...
    def post_comment(self, ticket_ref: str, body: str) -> CommentReceipt: ...
    def close_issue(self, ticket_ref: str, *, reason: str = "completed") -> None: ...


class ForgeAdapter(Protocol):
    def push_branch(self, worktree: Path, branch: str) -> None: ...
    def current_pr(self, branch: str) -> PullRequestInfo | None: ...
    def create_or_update_pr(
        self,
        branch: str,
        base: str,
        title: str,
        body: str,
        *,
        draft: bool = True,
    ) -> PullRequestInfo: ...
    def mark_pr_ready(self, pr_number: int) -> None: ...
    def merge_pr(
        self,
        pr_number: int,
        *,
        method: str = "squash",
        delete_branch: bool = True,
        auto: bool = False,
    ) -> MergeResult: ...
    def read_ci(self, head_sha: str) -> CiReport: ...


class DraftForgeAdapter(ForgeAdapter, Protocol):
    def review_draft(
        self, worktree: Path, branch: str, head: str, base: str, title: str, body: str
    ) -> PullRequestInfo: ...


class ChannelAdapter(Protocol):
    def fetch_comment(self, ref: str) -> HumanComment: ...
    def parse_commands(self, body: str, prefix: str = "/fixctl") -> list[HumanCommand]: ...
    def is_human_author(self, author: str, agent_accounts: Sequence[str]) -> bool: ...
