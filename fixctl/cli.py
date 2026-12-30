"""Project maintenance and ticket commands. Only publish can deliver a patch."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from fixctl.decision import external_review, observe, supplement
from fixctl.errors import Blocked, diagnostic
from fixctl.events import failures, record
from fixctl.integrations import RUNTIMES, detected, plan_install
from fixctl.proof import verify
from fixctl.publish import publish
from fixctl.runtime import hook
from fixctl.store import Record, Ticket, git, number, require, reviewer_command, settings, use_seals


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fixctl")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="action", required=True, metavar="COMMAND")
    setup = commands.add_parser("setup", aliases=["init"], help="Set up project files and skills")
    setup.add_argument("--runtime", choices=RUNTIMES)
    upgrade = commands.add_parser("update", help="Sync installed integrations in this project")
    upgrade.add_argument("--dry-run", action="store_true", help="Preview changes using the current CLI")
    commands.add_parser("doctor", help="Inspect this checkout without executing project commands")
    start = commands.add_parser("start", help="Pin an issue and open or resume its worktree")
    start.add_argument("--offline", action="store_true")
    start.add_argument("--title", default="")
    start.add_argument("--refresh", action="store_true", help="Archive previous proof and pin a new base")
    check = commands.add_parser(
        "verify", help="Run the frozen probe, project checks and optional independent reviewer"
    )
    mode = check.add_mutually_exclusive_group()
    mode.add_argument("--rerun", action="store_true")
    mode.add_argument("--supplement", type=Path, metavar="FILE", help="Answer an open evidence request")
    check.add_argument(
        "--review", action="store_true", help="Call the project's independent reviewer process"
    )
    send = commands.add_parser("publish", help="Create or update a draft, or record a local result offline")
    send.add_argument("--dry-run", action="store_true")
    send.add_argument(
        "--screenshots",
        action="store_true",
        help="Include explicitly reviewed Before/After pairs in the draft",
    )
    view = commands.add_parser("next", help="Inspect current evidence without changing the ticket")
    view.add_argument("--role", choices=("main", "investigator", "fixer", "reviewer"))
    view.add_argument("--failed", action="store_true", help="Locate failures in the current attempt")
    view.add_argument("--wait", type=int, default=0, metavar="SECONDS", help="Wait for the ticket lock")
    for cmd in (start, view, check, send):
        cmd.add_argument("issue", help="123, GH-123 or a GitHub issue URL")
    return parser


def view_ticket(t: Ticket, args: argparse.Namespace) -> Record:
    now = observe(t)
    role = args.role
    if role:
        red = now["red"]
        pending = "needs_evidence" in now
        rejected = now["verdict"] == "changes_requested"
        require(role != "reviewer" or not args.failed, "Reviewer starts from requirements alone")
        fields = ("ticket", "task", "directory", "worktree", "base", "head", "evidence")
        if role != "reviewer":
            fields += ("author_mode", "review_ready", "review_channel", "blocker", "warnings", "next_action")
        now = {k: now[k] for k in fields if k in now}
        now.update(role=role, issue="issue.json")
        if role == "reviewer":
            now["order"] = ["issue.json", "base..head", "evidence.json"]
        else:
            if role in ("investigator", "fixer"):
                now["probe"] = "artifacts/repro"
                if red:
                    proof = t.load("evidence")
                    if "regression" in proof:
                        now["regression"] = proof["regression"]
                    now["base_log"] = f"artifacts/{proof['base']['run']}/probe.log"
            if rejected:
                now["findings_file"] = "review.json"
            if pending:
                now["request_file"] = "review.json"
    if args.failed:
        now["failures"] = failures(t, now["head"])
    return now


def dispatch(args: argparse.Namespace) -> Record:
    root = args.repo.resolve()
    if not (root / ".git").exists():
        root = Path(git(root, "rev-parse", "--show-toplevel")).resolve()
    require(".fixctl" not in root.parts, "Run the controller from the main checkout")
    if args.action in ("doctor", "update"):
        configured = (root / ".fixctl.toml").exists()
        cfg = settings(root) if configured or args.action == "update" else {}
        plans = {name: plan_install(root, name) for name in detected(root)}
        reports = {name: plan.report for name, plan in plans.items()}
        if args.action == "doctor":
            return dict(
                configured=configured,
                integrations=reports,
                require_seals=use_seals(cfg),
                external_reviewer=bool(reviewer_command(root)),
                tests_configured=bool(
                    cfg.get("test_command") or any(p.get("test_cmd") for p in cfg.get("packages", []))
                ),
            )
        if not args.dry_run:
            for plan in plans.values():
                plan.apply()
        return dict(dry_run=args.dry_run, integrations=reports)
    if args.action in ("init", "setup"):
        ignored = root / ".gitignore"
        require(not ignored.is_symlink(), "Refusing linked .gitignore")
        plan = plan_install(root, args.runtime) if args.runtime else None
        config = root / ".fixctl.toml"
        if not config.exists():
            with config.open("x") as stream:
                stream.write(
                    'version = 2\n# test_command = "pytest -q"\n\n[project]\ndefault_branch = "main"\n'
                )
        settings(root)
        if not ignored.exists() or ".fixctl/" not in ignored.read_text().splitlines():
            with ignored.open("a") as stream:
                stream.write("\n.fixctl/\n")
        if plan:
            plan.apply()
        return dict(
            config=str(config), runtime=args.runtime, customized=plan.report["customized"] if plan else []
        )
    t = Ticket(root, number(args.issue))
    if args.action != "start" and not (t.path.is_dir() and t.private.is_dir()):
        raise Blocked("NO_TICKET", "Run start first", f"fixctl start {t.id}")
    wait = getattr(args, "wait", 0)
    require(0 <= wait <= 86400, "Wait must be between 0 and 86400 seconds")
    try:
        with t.locked(wait):
            return locked_command(t, args)
    except Blocked as exc:
        if args.action != "next" or exc.code != "TICKET_BUSY":
            raise
        check_issue_url(t, args.issue)
        return dict(ticket=t.id, task="wait", next_action=exc.action)


def check_issue_url(t: Ticket, issue: str) -> None:
    if issue.startswith("https:"):
        require(issue.split("#")[0].lower() == t.load("issue").get("url", "").lower(), "Wrong issue URL")


def locked_command(t: Ticket, args: argparse.Namespace) -> Record:
    if args.action != "start":
        check_issue_url(t, args.issue)
    if args.action == "next":
        return view_ticket(t, args)
    if args.action == "start":
        opened = time.time()
        existing = t.load("issue")
        t.start(args.issue, args.offline, args.title, args.refresh)
        if not existing or args.refresh:
            record(t, "refresh" if existing else "start", opened=opened)
    elif args.action == "verify":
        require(t.load("issue"), "Run start first")
        if args.supplement:
            supplement(t, args.supplement)
            record(t, "supplement")
        else:
            verify(t, args.rerun)
        if args.review:
            external_review(t)
    elif args.action == "publish":
        return publish(t, args.dry_run, args.screenshots)
    return observe(t)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv == ["hook"]:  # Host protocol only. Keep installed hook registrations working.
            return hook()
        print(json.dumps(dispatch(build_parser().parse_args(argv)), ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        print("fixctl: interrupted", file=sys.stderr)
        return 130
    except (ValueError, TypeError, AttributeError, KeyError, OSError, subprocess.TimeoutExpired) as exc:
        print(json.dumps(diagnostic(exc), ensure_ascii=False), file=sys.stderr)
        return 1
