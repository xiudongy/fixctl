"""Five commands. Only publish can deliver a patch."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from fixctl.decision import external_review, observe, supplement
from fixctl.metrics import failures, record, report
from fixctl.proof import verify
from fixctl.publish import publish
from fixctl.runtime import RUNTIMES, hook, install
from fixctl.store import Record, Ticket, git, number, require, settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fixctl")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init", help="Configure this checkout and optionally install a project skill")
    init.add_argument("--runtime", choices=RUNTIMES)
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
    view.add_argument("--perf", action="store_true", help="Show local timing, reviews and usage")
    view.add_argument("--timeline", action="store_true", help="Include recorded events and job timings")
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
        require(
            role != "reviewer" or not (args.failed or args.perf or args.timeline),
            "Reviewer starts from requirements alone",
        )
        now = {k: now[k] for k in ("ticket", "task", "directory", "worktree", "base", "head", "evidence")}
        now.update(role=role, issue="issue.json")
        if role == "reviewer":
            now["order"] = ["issue.json", "base..head", "evidence.json"]
        else:
            if role in ("investigator", "fixer"):
                now["probe"] = "artifacts/repro"
                if red:
                    proof = t.load("evidence")
                    now["base_log"] = f"artifacts/{proof['base']['run']}/probe.log"
            if rejected:
                now["findings_file"] = "review.json"
            if pending:
                now["request_file"] = "review.json"
    if args.failed:
        now["failures"] = failures(t, now["head"])
    if args.perf or args.timeline:
        now["perf"] = report(t, args.timeline)
    return now


def dispatch(args: argparse.Namespace) -> Record:
    root = args.repo.resolve()
    if not (root / ".git").exists():
        root = Path(git(root, "rev-parse", "--show-toplevel")).resolve()
    require(".fixctl" not in root.parts, "Run the controller from the main checkout")
    if args.action == "init":
        config = root / ".fixctl.toml"
        if not config.exists():
            with config.open("x") as stream:
                stream.write(
                    'version = 2\n# test_command = "pytest -q"\n\n[project]\ndefault_branch = "main"\n'
                )
        settings(root)
        ignored = root / ".gitignore"
        require(not ignored.is_symlink(), "Refusing linked .gitignore")
        if not ignored.exists() or ".fixctl/" not in ignored.read_text().splitlines():
            with ignored.open("a") as stream:
                stream.write("\n.fixctl/\n")
        if args.runtime:
            install(root, args.runtime)
        return dict(config=str(config), runtime=args.runtime)
    t = Ticket(root, number(args.issue))
    if args.action != "start":
        require(t.path.is_dir() and t.private.is_dir(), "Run start first")
    with t.locked():
        if args.issue.startswith("https:") and args.action != "start":
            require(
                args.issue.split("#")[0].lower() == t.load("issue").get("url", "").lower(), "Wrong issue URL"
            )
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
        print(f"fixctl: {exc}", file=sys.stderr)
        return 1
