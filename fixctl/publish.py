"""Only a pinned, reviewed commit can be sent to the issue's own repository."""

from __future__ import annotations

import json
import re

from fixctl.core.privacy import load_local_secrets, scan_privacy
from fixctl.decision import observe
from fixctl.metrics import record
from fixctl.screenshots import comparison_table
from fixctl.store import Record, Ticket, check_user, git, origin, read, require, run, settings, sha, write


def render(t: Ticket, now: Record) -> str:
    review = t.load("review")
    proof = t.load("evidence")
    rows = [
        f"| {key} | {status} | {proof['fix']['acs'][key]} |" for key, status in proof["base"]["acs"].items()
    ]
    # Keep untrusted issue text, agent output, environment and raw logs local.
    return "\n".join(
        [
            f"Fixes #{t.id}"
            if settings(t.root).get("tracker", {}).get("close_issue_on_merge", True)
            else f"Refs #{t.id}",
            "",
            f"Verified `{now['base']}` → `{now['head']}`",
            "",
            "| AC | Base | Fix |",
            "|---|---|---|",
            *rows,
            "",
            "Project tests passed. Independent review approved.",
            f"Evidence SHA-256 `{review['evidence']}`",
            "",
        ]
    )


def live_base(t: Ticket, issue: Record) -> str:
    if issue["offline"]:
        return git(t.root, "rev-parse", "HEAD")
    require(origin(t.root) == issue["repo"], "Remote changed")
    check_user(t.root, settings(t.root))
    branch = "refs/heads/" + issue["branch"]
    tip, ref = git(t.root, "ls-remote", "--exit-code", "origin", branch).split()
    require(ref == branch, "Unexpected base branch")
    return tip


def check_advance(t: Ticket, now: Record, issue: Record, tip: str) -> None:
    base = now["base"]
    if tip == base:
        return
    if not issue["offline"]:
        options = ("--no-tags", "--no-write-fetch-head", "--refmap=")
        git(t.root, "fetch", *options, "origin", "refs/heads/" + issue["branch"])
    error = "Base changed. Fetch, integrate and start --refresh"
    require(not git(t.root, "rev-list", "-1", base, "--not", tip), error)
    # With renames disabled each raw record has exactly one path, even for a move.
    diff = ("diff", "--raw", "-z", "--no-renames", "--ignore-submodules=none", base)
    changes = git(t.root, *diff, tip, "--").split("\0")[:-1]
    for meta, path in zip(changes[::2], changes[1::2], strict=True):
        require(
            meta.startswith((":100644 100644 ", ":000000 100644 "))
            and (path == "README.md" or (path.startswith("docs/") and path.endswith(".md")))
            and not path.lower().endswith("/agents.md"),
            error,
        )
    if changes:
        require(not git(t.root, "--literal-pathspecs", *diff, now["head"], "--", *changes[1::2]), error)


def issue_text(data: Record):
    return data["number"], data["url"], data["title"].strip(), data["body"].replace("\r\n", "\n").strip("\n")


def draft(t: Ticket, now: Record, issue: Record, body: str, screenshots: bool, tip: str) -> str:
    repo = issue["repo"]
    base = issue["branch"]
    head = now["head"]

    def fresh():
        require(live_base(t, issue) == tip, "Base moved during publication. Retry publish")
        require(observe(t) == now, "Local evidence changed before publication")

    def open_pr(heads: set[str]) -> Record:
        fields = "number,headRefOid,baseRefName,isCrossRepository,isDraft,url"
        args = ("--repo", repo, "--head", t.branch, "--state", "open", "--json", fields)
        prs = json.loads(run(t.root, "gh", "pr", "list", *args))
        if not prs:
            return {}
        pr = prs[0]
        require(
            len(prs) == 1
            and pr["isDraft"]
            and not pr["isCrossRepository"]
            and pr["baseRefName"] == base
            and pr["headRefOid"] in heads,
            "Refusing to update an unrelated or ready PR",
        )
        return pr

    previous = t.private / "published"
    existing = open_pr({head, read(previous)["head"]} if previous.is_file() else {head})
    if now["task"] == "done":
        require(existing.get("url") == now["url"], "Original draft is no longer available")
    if screenshots:
        table = comparison_table(t, now, fresh)
        privacy_check(t, table)
        body += table
    fresh()
    ref = f"refs/heads/{t.branch}"
    git(t.root, "push", "--no-follow-tags", "origin", f"{head}:{ref}")
    remote = git(t.root, "ls-remote", "--exit-code", "origin", ref)
    require(remote.split() == [head, ref], "Remote head differs from reviewed commit")
    pr = open_pr({head})
    require(existing.get("number") == pr.get("number"), "PR changed during publication")
    fresh()
    args = ("--repo", repo, "--body-file", "-")
    if pr:
        run(t.root, "gh", "pr", "edit", str(pr["number"]), *args, stdin=body)
        return pr["url"]
    options = ("--draft", "--base", base, "--head", t.branch, "--title", f"Fix #{t.id}")
    return run(t.root, "gh", "pr", "create", *args, *options, stdin=body)


def privacy_check(t: Ticket, text: str) -> None:
    privacy = settings(t.root).get("privacy", {})
    terms = load_local_secrets(t.root, privacy.get("secret_env_files", [".env", ".env.local"]), [t.wt])
    hits = scan_privacy(text, terms, privacy.get("extra_patterns"))
    require(not hits, f"Publication blocked by privacy checks {hits}")


def publish(t: Ticket, dry: bool, screenshots: bool = False) -> Record:
    now = observe(t)
    if now["task"] == "done" and (not screenshots or read(t.private / "published").get("screenshots")):
        return now
    require(now["task"] in ("publish", "done"), f"Cannot publish. Next task is {now['task']}")
    issue = t.load("issue")
    require(not screenshots or dry or not issue["offline"], "Offline tickets can only preview screenshots")
    tip = live_base(t, issue)
    check_advance(t, now, issue, tip)
    body = render(t, now)
    if tip != now["base"]:
        body += f"\nBase advanced to `{tip}`. Verification covers only the commits above.\n"
    span = f"{now['base']}..{now['head']}"
    changes = git(t.wt, "log", "--format=%B", "-p", "--no-ext-diff", span)
    privacy_check(t, body + "\n" + changes)
    if issue["offline"]:
        require(live_base(t, issue) == tip, "Base moved during publication. Retry publish")
    else:
        upstream = t.github_issue(issue["repo"])
        require(issue_text(upstream) == issue_text(issue), "Issue changed. Inspect it before start --refresh")
    require(observe(t) == now, "Local evidence changed before publication")
    if dry:
        if screenshots:
            body += comparison_table(t, now)
        return dict(now, preview=body)
    url = "" if issue["offline"] else draft(t, now, issue, body, screenshots, tip)
    if not issue["offline"]:
        require(
            re.fullmatch(rf"https://github\.com/{re.escape(issue['repo'])}/pull/\d+", url, re.I),
            "Unexpected PR URL",
        )
        require(observe(t) == now, "Evidence changed during publication. Inspect the remote manually")
    receipt = dict(
        head=now["head"],
        evidence=now["evidence"],
        review=sha(t.path / "review.json"),
        url=url,
        screenshots=screenshots,
    )
    write(t.artifacts / "published.json", receipt)
    write(t.private / "published", receipt)
    record(t, "published", head=now["head"], offline=issue["offline"])
    return dict(now, task="done", next_action="stop", published=True, url=url, screenshots=screenshots)
