"""Accept named host events."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

from fixctl.core.shell import WRITE_TOOLS, check_shell_command
from fixctl.decision import check_author, observe, submit_review
from fixctl.errors import Blocked, diagnostic
from fixctl.integrations import plan_install
from fixctl.proof import unchanged, valid
from fixctl.store import Record, Ticket, read, require, settings, sha, write


def install(root: Path, runtime: str) -> None:
    plan_install(root, runtime).apply()


def stop(root: Path, actor: str, role: str) -> None:
    for file in (root / ".fixctl").glob("[0-9]*/issue.json"):
        t = Ticket(root, file.parent.name)
        pending = t.private / "pending"
        if not pending.is_file() or read(pending)["actor"] != actor:
            continue
        with t.locked(wait=2):
            record = read(pending)
            require(record["actor"] == actor and record["role"] == role, "Mismatched host role")
            if role == "fixctl-fixer":
                write(t.private / "fixer", dict(head=t.check_head(t.load("issue")["base"]), actor=actor))
            else:
                response = t.artifacts / "verdict.json"
                require(sha(response) == record["digest"], "Reviewer output changed")
                submit_review(t, read(response), actor)
            pending.unlink()


def guard(event: Record, root: Path) -> None:
    name = event.get("hook_event_name") or event.get("hookEventName") or event.get("eventName")
    call = event.get("toolCall", {})
    args = event.get("tool_input") or call.get("args", {})
    tool = event.get("tool_name") or call.get("name", "")
    role = event.get("agent_type") or event.get("subagent_type") or ""
    agent = event.get("agent_id") or event.get("subagent_id")
    actor = f"host:{agent}"
    if name in ("SubagentStop", "Stop") and agent and role in ("fixctl-fixer", "fixctl-reviewer"):
        stop(root, actor, role)
    if name != "PreToolUse":
        return
    command = args.get("command") or args.get("cmd") or args.get("CommandLine", "")
    if isinstance(command, list):
        command = " ".join(command)
    if command:
        branch = (
            settings(root).get("project", {}).get("default_branch", "main")
            if (root / ".fixctl.toml").is_file()
            else "main"
        )
        refusal = check_shell_command(command, default_branch=branch, tickets_root=root / ".fixctl")
        require(not refusal, refusal or "")
        require(
            not re.search(
                r"\b(?:update-ref|fixctl\.(?:reviewer|image[uU]ploader))\b|\.git/fixctl|[>]\s*\S*\.fixctl\.toml",
                command,
            ),
            "Host-owned settings",
        )
    path = args.get("file_path") or args.get("TargetFile") or args.get("path") or args.get("notebook_path")
    cwd = Path(event.get("cwd") or root).resolve()
    target = (cwd / path).resolve() if path and tool in WRITE_TOOLS else None
    if target:
        require(
            target.name != ".fixctl.toml" and ".git/fixctl" not in str(target), "Protected controller files"
        )
        if ".fixctl" in target.parts:
            require(
                not re.fullmatch(r"(?:state|issue|evidence|review(?:-.*)?)\.json", target.name),
                "Protected ticket record",
            )
    if not (root / ".fixctl.toml").exists():
        return
    for file in (root / ".fixctl").glob("[0-9]*/issue.json"):
        t = Ticket(root, file.parent.name)
        if not file.parent.name.isdecimal():
            continue
        if target and target.is_relative_to(t.path):
            if role == "fixctl-investigator" and target.is_relative_to(t.artifacts / "scratch"):
                return
            if target.is_relative_to(t.artifacts / "repro"):
                require(
                    role not in ("fixctl-fixer", "fixctl-reviewer"),
                    "Only the investigator may write the oracle",
                )
                require(not t.load("evidence"), "Oracle already frozen")
                return
            require(
                target == t.artifacts / "verdict.json" and role == "fixctl-reviewer" and agent,
                "Only an identified reviewer can submit a verdict",
            )
            content = args.get("content")
            require(isinstance(content, str), "Write the complete review once")
            with t.locked():
                now = observe(t)
                require(now["task"] == "review", "No review due")
                if t.load("issue")["seals"]:
                    check_author(t, now["head"], actor)
                write(
                    t.private / "pending",
                    dict(actor=actor, role=role, digest=hashlib.sha256(content.encode()).hexdigest()),
                )
            return
        touches = (target and target.is_relative_to(t.wt)) or (
            command
            and (cwd.is_relative_to(t.wt) or re.search(rf"\.fixctl/worktrees/{t.id}(?!\d)", command))
            and re.search(r"\bgit\b.*\bcommit\b", command)
        )
        if touches:
            require(
                role not in ("fixctl-reviewer", "fixctl-investigator", "fixctl-reproducer"),
                "Only the fixer may change the patch",
            )
            issue = t.load("issue")
            proof = t.load("evidence")
            unchanged(t, issue, proof)
            require(valid(t, proof.get("base", {}), issue["base"]), "Reproduce the defect first")
            if issue["seals"] and (role != "fixctl-fixer" or not agent):
                raise Blocked(
                    "NAMED_FIXER_REQUIRED",
                    "Expected a named fixer",
                    "Assign the worktree to fixctl-fixer before editing.",
                )
            if role == "fixctl-fixer" and agent:
                with t.locked():
                    write(t.private / "pending", dict(actor=actor, role=role))
    if target and role in ("fixctl-fixer", "fixctl-investigator", "fixctl-reproducer", "fixctl-reviewer"):
        require(
            role == "fixctl-fixer" and target.is_relative_to(root / ".fixctl/worktrees"),
            "Role cannot edit the main checkout",
        )


def handle_hook_event(event: Record, repo_root: Path | None = None) -> tuple[int, str]:
    try:
        cwd = Path(event.get("cwd") or (event.get("workspacePaths") or [Path.cwd()])[0]).resolve()
        root = repo_root or next((p.parent for p in cwd.parents if p.name == ".fixctl"), None)
        root = root or next((p for p in [cwd, *cwd.parents] if (p / ".fixctl.toml").is_file()), cwd)
        guard(event, root)
        return 0, ""
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        error = diagnostic(exc)
        return 2, f"{error['code']} {error['message']} · {error['next_action']}"


def hook() -> int:
    event = json.load(sys.stdin)
    code, message = handle_hook_event(event)
    if "toolCall" in event or "conversationId" in event:
        print(json.dumps(dict(decision="deny" if code else "allow", reason=message)))
        return 0
    if message:
        print(message, file=sys.stderr)
    return code
