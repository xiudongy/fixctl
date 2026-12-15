"""Only a pinned, reviewed commit can be sent to the issue's own repository."""

from __future__ import annotations

import json
import re

from fixctl.core.privacy import load_local_secrets, scan_privacy
from fixctl.decision import observe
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


def fresh(t: Ticket, now: Record, issue: Record) -> None:
    require(observe(t) == now, "Local evidence changed before publication")
    if issue["offline"]:
        require(git(t.root, "rev-parse", "HEAD") == now["base"], "Local base advanced")
        return
    require(origin(t.root) == issue["repo"], "Remote changed")
    check_user(t.root, settings(t.root))
    branch = "refs/heads/" + issue["branch"]
    remote = git(t.root, "ls-remote", "--exit-code", "origin", branch)
    require(remote.split() == [now["base"], branch], "Base advanced. Fetch, rebase and start --refresh")


def draft(t: Ticket, now: Record, issue: Record, body: str, screenshots: bool) -> str:
    repo = issue["repo"]
    base = issue["branch"]
    head = now["head"]

    def open_pr():
        return json.loads(
            run(
                t.root,
                "gh",
                "pr",
                "list",
                "--repo",
                repo,
                "--head",
                t.branch,
                "--state",
                "open",
                "--json",
                "number,headRefOid,baseRefName,isCrossRepository,isDraft,url",
            )
        )

    upstream = json.loads(
        run(t.root, "gh", "issue", "view", t.id, "--repo", repo, "--json", "title,body,url,number")
    )
    require(
        all(upstream.get(k) == issue.get(k) for k in ("title", "body", "url", "number")),
        "Issue changed. Inspect it before start --refresh",
    )
    existing = open_pr()
    if now["task"] == "done":
        require(existing and existing[0]["url"] == now["url"], "Original draft is no longer available")
    if existing:
        pr = existing[0]
        require(
            len(existing) == 1
            and pr["isDraft"]
            and not pr["isCrossRepository"]
            and pr["baseRefName"] == base
            and pr["headRefOid"]
            in {head, read(t.private / "published")["head"] if (t.private / "published").is_file() else ""},
            "Refusing to update an unrelated or ready PR",
        )
    if screenshots:
        table = comparison_table(t, now, lambda: fresh(t, now, issue))
        privacy_check(t, table)
        body += table
    fresh(t, now, issue)
    git(t.root, "push", "--no-follow-tags", "origin", f"{head}:refs/heads/{t.branch}")
    fresh(t, now, issue)
    remote = git(t.root, "ls-remote", "--exit-code", "origin", f"refs/heads/{t.branch}")
    require(remote.split() == [head, f"refs/heads/{t.branch}"], "Remote head differs from reviewed commit")
    prs = open_pr()
    require([p["number"] for p in existing] == [p["number"] for p in prs], "PR changed during publication")
    fresh(t, now, issue)
    if prs:
        pr = prs[0]
        require(
            len(prs) == 1
            and pr["isDraft"]
            and not pr["isCrossRepository"]
            and pr["headRefOid"] == head
            and pr["baseRefName"] == base,
            "Refusing to edit an unexpected or ready PR",
        )
        run(t.root, "gh", "pr", "edit", str(pr["number"]), "--repo", repo, "--body-file", "-", stdin=body)
        return pr["url"]
    return run(
        t.root,
        "gh",
        "pr",
        "create",
        "--repo",
        repo,
        "--draft",
        "--base",
        base,
        "--head",
        t.branch,
        "--title",
        f"Fix #{t.id}",
        "--body-file",
        "-",
        stdin=body,
    )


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
    body = render(t, now)
    span = f"{now['base']}..{now['head']}"
    changes = git(t.wt, "log", "--format=%B", "-p", "--no-ext-diff", span)
    privacy_check(t, body + "\n" + changes)
    fresh(t, now, issue)
    if dry:
        if screenshots:
            body += comparison_table(t, now)
        return dict(now, preview=body)
    url = "" if issue["offline"] else draft(t, now, issue, body, screenshots)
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
    return dict(now, task="done", published=True, url=url, screenshots=screenshots)
