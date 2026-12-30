"""Project maintenance and ticket commands. Only publish can deliver a patch."""

from __future__ import annotations

import argparse
import contextlib
import json
import subprocess
import sys
import time
from pathlib import Path

from fixctl.decision import external_review, observe, supplement
from fixctl.errors import Blocked, diagnostic
from fixctl.events import active, busy, failures, record
from fixctl.integrations import RUNTIMES, detected, plan_install
from fixctl.preflight import inspect_repo
from fixctl.proof import verify
from fixctl.publish import publish
from fixctl.runtime import hook
from fixctl.store import Record, Ticket, git, number, require, settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fixctl")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="action", required=True, metavar="COMMAND")
    setup = commands.add_parser("setup", aliases=["init"], help="Set up project files and skills")
    setup.add_argument("--runtime", choices=RUNTIMES)
    upgrade = commands.add_parser("update", help="Sync installed integrations in this project")
    upgrade.add_argument("--dry-run", action="store_true", help="Preview changes using the current CLI")
    doctor = commands.add_parser("doctor", help="Inspect this checkout without executing project commands")
    doctor.add_argument("--runtime", choices=RUNTIMES)
    doctor.add_argument("--run-setup", action="store_true", help="Run trusted setup in a temporary checkout")
    start = commands.add_parser("start", help="Pin an issue and open or resume its worktree")
    start.add_argument("--offline", action="store_true")
    start.add_argument("--title", default="")
    start.add_argument("--refresh", action="store_true", help="Archive previous proof and pin a new base")
    view = commands.add_parser("next", help="Inspect current evidence without changing the ticket")
    view.add_argument("--role", choices=("main", "investigator", "fixer", "reviewer"))
    view.add_argument("--wait", type=int, default=0, metavar="SECONDS", help="Wait for the ticket lock")
    view.add_argument("--explain", action="store_true", help="Show which checks verify would reuse or run")
    view.add_argument("--failed", action="store_true", help="Locate failures in the current attempt")
    check = commands.add_parser("verify", help="Run the frozen probe and project checks")
    mode = check.add_mutually_exclusive_group()
    mode.add_argument("--rerun", action="store_true")
    mode.add_argument("--supplement", type=Path, metavar="FILE", help="Answer an open evidence request")
    check.add_argument("--review", action="store_true", help="Run the independent reviewer")
    send = commands.add_parser("publish", help="Create or update a draft, or record a local result offline")
    send.add_argument("--dry-run", action="store_true")
    send.add_argument("--screenshots", action="store_true", help="Include reviewed Before/After pairs")
    for cmd in (start, view, check, send):
        cmd.add_argument("issue", help="123, GH-123 or a GitHub issue URL")
    return parser


def view_ticket(t: Ticket, args: argparse.Namespace) -> Record:
    now = observe(t, explain=args.explain)
    role = args.role
    if role:
        fields = ("ticket", "task", "directory", "worktree", "base", "head", "evidence")
        view = {k: now[k] for k in fields}
        view.update(role=role, issue="issue.json")
        if role == "reviewer":
            require(
                not (args.failed or args.explain),
                "Reviewer starts from requirements alone",
            )
            view["order"] = ["issue.json", "base..head", "evidence.json"]
            return view
        shared = ("author_mode", "review_channel", "review_ready", "next_action", "blocker", "warnings")
        view.update({k: now[k] for k in shared if k in now})
        if role in ("investigator", "fixer"):
            view["probe"] = "artifacts/repro"
            if now["red"]:
                proof = t.load("evidence")
                view["base_log"] = f"artifacts/{proof['base']['run']}/probe.log"
                if "regression" in proof:
                    view["regression"] = proof["regression"]
        if now["verdict"] == "changes_requested":
            view["findings_file"] = "review.json"
        if "needs_evidence" in now:
            view["request_file"] = "review.json"
        if args.explain:
            view["verification"] = now["verification"]
        now = view
    if args.failed:
        now["failures"] = failures(t, now["head"])
    return now


def setup_project(root: Path, runtime: str | None) -> Record:
    config, ignored = root / ".fixctl.toml", root / ".gitignore"
    require(not ignored.is_symlink(), "Refusing linked .gitignore")
    plan = plan_install(root, runtime) if runtime else None
    if not config.exists():
        with config.open("x") as stream:
            stream.write('version = 2\n# test_command = "pytest -q"\n\n[project]\ndefault_branch = "main"\n')
    settings(root)
    if not ignored.exists() or ".fixctl/" not in ignored.read_text().splitlines():
        with ignored.open("a") as stream:
            stream.write("\n.fixctl/\n")
    if plan:
        plan.apply()
    return dict(config=str(config), runtime=runtime, diagnostics=inspect_repo(root, runtime))


def update_project(root: Path, dry_run: bool) -> Record:
    settings(root)
    # Validate every destination before applying any plan.
    plans = {name: plan_install(root, name) for name in detected(root)}
    changes = {name: plan.report for name, plan in plans.items()}
    if not dry_run:
        for plan in plans.values():
            plan.apply()
    diagnostics = inspect_repo(root, integrations=changes if dry_run else None)
    return dict(dry_run=dry_run, integrations=changes, diagnostics=diagnostics)


def dispatch(args: argparse.Namespace) -> Record:
    root = args.repo.resolve()
    if not (root / ".git").exists():
        root = Path(git(root, "rev-parse", "--show-toplevel")).resolve()
    require(".fixctl" not in root.parts, "Run the controller from the main checkout")
    if args.action == "doctor":
        return inspect_repo(root, args.runtime, run_setup=args.run_setup)
    if args.action == "update":
        return update_project(root, args.dry_run)
    if args.action in ("setup", "init"):
        return setup_project(root, args.runtime)
    t = Ticket(root, number(args.issue))
    if args.action != "start" and not (t.path.is_dir() and t.private.is_dir()):
        raise Blocked("NO_TICKET", "Run start first", f"fixctl start {t.id}")
    wait = getattr(args, "wait", 0)
    require(0 <= wait <= 86400, "Wait must be between 0 and 86400 seconds")
    try:
        with t.locked(wait):
            try:
                return locked_command(t, args)
            finally:
                if args.action == "verify":
                    with contextlib.suppress(OSError):
                        (t.private / "active").unlink(missing_ok=True)
    except Blocked as exc:
        if exc.code == "TICKET_BUSY" and args.action == "next":
            check_issue_url(t, args.issue)
            return busy(t)
        raise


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
            event = "refresh" if existing else "start"
            record(t, event, opened=opened, run=t.load("issue")["run"], offline=args.offline)
    elif args.action == "verify":
        require(t.load("issue"), "Run start first")
        if args.supplement:
            supplement(t, args.supplement)
            record(t, "supplement")
        else:
            verify(t, args.rerun)
        if args.review:
            active(t, phase="review", head=t.head)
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
