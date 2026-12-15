"""Five commands. Only publish can deliver a patch."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from fixctl.decision import external_review, observe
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
    check.add_argument("--rerun", action="store_true")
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
    for cmd in (
        start,
        commands.add_parser("next", help="Inspect current evidence without changing the ticket"),
        check,
        send,
    ):
        cmd.add_argument("issue", help="123, GH-123 or a GitHub issue URL")
    return parser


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
        if args.action == "start":
            t.start(args.issue, args.offline, args.title, args.refresh)
        elif args.action == "verify":
            require(t.load("issue"), "Run start first")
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
    except (ValueError, TypeError, AttributeError, KeyError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"fixctl: {exc}", file=sys.stderr)
        return 1
