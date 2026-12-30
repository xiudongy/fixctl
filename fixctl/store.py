"""One isolated worktree per issue. Mutable files have independent integrity pins in Git's private directory."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any
from uuid import uuid4

from fixctl.errors import Blocked

Record = dict[str, Any]


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def run(root: Path, *args: str, stdin: str | None = None, timeout: int = 120) -> str:
    result = subprocess.run(args, cwd=root, capture_output=True, text=True, input=stdin, timeout=timeout)
    if result.returncode:
        raise ValueError(f"{args[0]} failed: {result.stderr.strip()[:350]}")
    return result.stdout.strip()


def git(root: Path, *args: str) -> str:
    return run(root, "git", *args)


def read(path: Path) -> Record:
    require(not path.is_symlink(), f"Unexpected symlink {path.name}")
    data = json.loads(path.read_bytes())
    require(isinstance(data, dict), f"Expected object in {path.name}")
    return data


def write(path: Path, data: Record) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(json.dumps(data, ensure_ascii=False, indent=2).encode() + b"\n")
    os.replace(stream.name, path)


def sha(path: Path) -> str:
    require(path.is_file() and not path.is_symlink(), f"Missing or unsafe {path.name}")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def snapshot(path: Path) -> tuple[str, frozenset[str]]:
    """Return the digest and file names from the same directory scan."""
    hashes = {}
    require(path.is_dir() and not path.is_symlink(), f"Missing or unsafe {path.name}")
    for p in sorted(path.rglob("*")):
        require(not p.is_symlink(), "Evidence cannot contain symlinks")
        if not p.is_dir():
            hashes[str(p.relative_to(path))] = sha(p)
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(), frozenset(hashes)


def digest(path: Path) -> str:
    return snapshot(path)[0]


def number(ref: str) -> str:
    match = re.fullmatch(
        r"(?:GH-|#|https://github\.com/[\w.-]+/[\w.-]+/issues/)?([1-9]\d{0,15})(?:#issuecomment-\d+)?", ref
    )
    if not match:
        raise ValueError("Use an issue number, GH-123 or a GitHub issue URL")
    return match[1]


def origin(root: Path) -> str:
    url = git(root, "remote", "get-url", "--all", "origin")
    require(
        url == git(root, "remote", "get-url", "--push", "--all", "origin"), "Different push URL on origin"
    )
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?", url
    )
    if not match:
        raise ValueError("Expected a GitHub origin. Use --offline for local work.")
    return match[1]


def check_user(root: Path, cfg: Record) -> None:
    users = {
        section["gh_user"].lower()
        for section in (cfg.get("tracker", {}), cfg.get("forge", {}))
        if section.get("gh_user")
    }
    if users:
        require(
            users == {run(root, "gh", "api", "user", "--jq", ".login").lower()}, "GitHub account mismatch"
        )


def reviewer_command(root: Path) -> str:
    return git(root, "config", "--local", "--default", "", "--get", "fixctl.reviewer")


def use_seals(cfg: Record) -> bool:
    return bool(
        cfg.get("governance", {}).get("require_seals", False) or os.environ.get("FIXCTL_AGENT_SEALS") == "1"
    )


def settings(root: Path) -> Record:
    file = root / ".fixctl.toml"
    require(file.is_file() and not file.is_symlink(), "Run fixctl setup first")
    cfg = tomllib.loads(file.read_text())
    if cfg.get("version") not in (1, 2):
        raise Blocked(
            "UNSUPPORTED_CONFIG",
            "Unsupported .fixctl.toml",
            "Review the schema and migrate to version 2 before retrying.",
        )
    verifier = cfg.get("verifier", {})
    for section in ("project", "governance", "verifier"):
        require(isinstance(cfg.get(section, {}), dict), f"Invalid {section} section")
    require(
        type(cfg.get("governance", {}).get("require_seals", False)) is bool, "Expected boolean require_seals"
    )
    require(
        isinstance(cfg.get("packages", []), list)
        and all(isinstance(p, dict) and isinstance(p.get("path", "."), str) for p in cfg.get("packages", [])),
        "Invalid packages",
    )
    for command in (
        cfg.get("test_command"),
        cfg.get("project", {}).get("worktree_setup_cmd"),
        *(p.get("test_cmd") for p in cfg.get("packages", [])),
    ):
        require(
            command is None or (isinstance(command, str) and (not command or command.strip())),
            "Expected a nonempty command",
        )
    require(
        type(verifier.get("timeout_seconds", 300)) is int and verifier.get("timeout_seconds", 300) > 0,
        "Expected a positive verification timeout",
    )
    python = verifier.get("python", ["python3"])
    require(
        isinstance(python, list)
        and python
        and all(isinstance(arg, str) and arg.strip() and "\0" not in arg for arg in python),
        "Set verifier.python to a nonempty array of Python command arguments",
    )
    isolated = verifier.get("isolated_checks", False)
    workers = verifier.get("workers", 1)
    environment = verifier.get("environment_id")
    require(type(isolated) is bool, "Expected a boolean verifier.isolated_checks")
    require(type(workers) is int and workers in (1, 2), "Set verifier.workers to 1 or 2")
    require(isolated or workers == 1, "Parallel checks require verifier.isolated_checks")
    require(
        not isolated or (isinstance(environment, str) and environment.strip()),
        "Set verifier.environment_id before reusing isolated checks",
    )
    require(
        cfg.get("verifier", {}).get("mode", "worktree") == "worktree",
        "Move ephemeral setup and cleanup into the probe first",
    )
    require(cfg.get("forge", {}).get("auto_merge", "off") == "off", "Automatic merge is unsupported")
    return cfg


@dataclass(frozen=True)
class Ticket:
    root: Path
    id: str

    @property
    def path(self) -> Path:
        return self.root / ".fixctl" / self.id

    @property
    def wt(self) -> Path:
        return self.root / ".fixctl" / "worktrees" / self.id

    @property
    def artifacts(self) -> Path:
        return self.path / "artifacts"

    @property
    def branch(self) -> str:
        return f"fixctl/{self.id}"

    @cached_property
    def private(self) -> Path:
        meta = self.root / ".git"
        if meta.is_file():
            meta = Path(git(self.root, "rev-parse", "--path-format=absolute", "--git-dir"))
        require(meta.is_dir(), "Missing Git directory")
        return meta / "fixctl" / self.id

    @contextmanager
    def locked(self, wait: int = 0):
        require(self.id == number(self.id), "Invalid ticket")
        for path in (self.path.parent, self.path, self.artifacts, self.wt.parent, self.wt, self.private):
            require(path.resolve() == path, f"Refusing linked path {path}")
        self.private.mkdir(parents=True, exist_ok=True)
        with (self.private / "lock").open("a") as lock:
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise Blocked(
                            "TICKET_BUSY", "Ticket is in use", f"fixctl next {self.id} --wait 60"
                        ) from exc
                    time.sleep(min(remaining, 0.1))
            yield

    def pin(self, name: str, data: Record) -> None:
        write(self.path / f"{name}.json", data)
        write(self.private / name, {"digest": sha(self.path / f"{name}.json")})

    def load(self, name: str) -> Record:
        pin = self.private / name
        file = self.path / f"{name}.json"
        if not pin.exists() and not file.exists():
            return {}
        require(file.is_file() and not file.is_symlink(), f"Missing or linked {name}")
        raw = file.read_bytes()
        require(
            pin.is_file() and hashlib.sha256(raw).hexdigest() == read(pin)["digest"],
            f"{name} changed outside fixctl",
        )
        return json.loads(raw)

    @property
    def head(self) -> str:
        require((self.wt / ".git").is_file(), "Ticket worktree unavailable")
        rows = git(self.wt, "status", "--branch", "--porcelain=v2", "--untracked-files=all").splitlines()
        require(f"# branch.head {self.branch}" in rows, "Unexpected ticket branch")
        if not all(row.startswith("# branch.") for row in rows):
            raise Blocked(
                "DIRTY_WORKTREE",
                "Uncommitted ticket changes",
                "Inspect git status in the ticket worktree and commit intended changes.",
            )
        require(rows[0].startswith("# branch.oid "), "No ticket commit")
        return rows[0].split()[-1]

    def check_head(self, base: str) -> str:
        head = self.head
        if head != base:
            require(git(self.wt, "merge-base", base, head) == base, "Ticket head does not descend from base")
            require(git(self.wt, "diff", "--name-only", base, head), "Empty patch")
        return head

    def reviewer(self) -> str:
        return reviewer_command(self.root)

    def uploader(self) -> str:
        return git(self.root, "config", "--local", "--default", "", "--get", "fixctl.imageUploader")

    def github_issue(self, repo: str) -> Record:
        fields = "title,body,url,number"
        source = json.loads(run(self.root, "gh", "issue", "view", self.id, "--repo", repo, "--json", fields))
        require(str(source["number"]) == self.id, "Wrong issue")
        return source

    def start(self, ref: str, offline: bool, title: str, refresh: bool) -> None:
        cfg = settings(self.root)
        issue = self.load("issue")
        if issue and ref.startswith("https:"):
            require(
                ref.lower().startswith(f"https://github.com/{issue['repo'].lower()}/issues/"),
                "Issue belongs to another project",
            )
        if issue and not refresh:
            require(issue["offline"] == offline, "Ticket mode already pinned")
            return
        if offline:
            require(not ref.startswith("https:"), "Use an issue number in offline mode")
        project = cfg.get("project", {})
        repo = ""
        branch = project.get("default_branch", "main")
        if offline:
            require(title or issue, "--offline requires --title")
            base = git(self.root, "rev-parse", "HEAD")
            source = {"title": title or issue["title"]}
        else:
            repo = origin(self.root)
            git(self.root, "check-ref-format", "--branch", branch)
            check_user(self.root, cfg)
            if ref.startswith("https:"):
                require(
                    ref.lower().startswith(f"https://github.com/{repo.lower()}/issues/"),
                    "Issue belongs to a different repository",
                )
            for key in ("tracker", "forge"):
                section = cfg.get(key, {})
                require(
                    section.get("provider", "github") == "github" and section.get("repo", repo) in (repo, ""),
                    "Configured repository differs from origin",
                )
            source = self.github_issue(repo)
            git(self.root, "fetch", "origin", branch)
            base = git(self.root, "rev-parse", "FETCH_HEAD")
        if issue:
            require(issue["offline"] == offline and issue["repo"] == repo, "Ticket source cannot change")
            head = self.check_head(base)
            review = self.load("review")
            require(
                not (review.get("head") == head and review.get("verdict") == "changes_requested"),
                "Resolve findings before restarting",
            )
            fixer = self.private / "fixer"
            keep_author = (
                issue["seals"] and use_seals(cfg) and fixer.is_file() and read(fixer).get("head") == head
            )
            backup = self.artifacts / ("previous-" + sha(self.path / "issue.json")[:16])
            backup.mkdir()
            for name in ("issue", "review", "evidence"):
                path = self.path / f"{name}.json"
                if name == "review" and review.get("head") == head and review.get("request"):
                    # Refresh discards supplements. Keep the original pinned question, never an approval.
                    write(backup / path.name, review)
                    continue
                if path.is_file():
                    path.rename(backup / path.name)
                (self.private / name).unlink(missing_ok=True)
            (self.private / "pending").unlink(missing_ok=True)
            if not keep_author:
                fixer.unlink(missing_ok=True)
        else:
            require(not self.path.exists() and not self.wt.exists(), "Refusing to reuse unmanaged files")
            git(self.root, "worktree", "add", "-b", self.branch, str(self.wt), base)
            self.artifacts.mkdir(parents=True)
            (self.artifacts / "repro").mkdir()

        self.pin(
            "issue",
            dict(
                **source,
                base=base,
                offline=offline,
                repo=repo,
                branch=branch,
                run=uuid4().hex,
                config=sha(self.root / ".fixctl.toml"),
                reviewer=hashlib.sha256(self.reviewer().encode()).hexdigest(),
                uploader=hashlib.sha256(self.uploader().encode()).hexdigest(),
                seals=use_seals(cfg),
            ),
        )
