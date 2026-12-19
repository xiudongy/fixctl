"""Run the same frozen oracle on isolated checkouts. Only measured, complete results earn credit."""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Timer
from uuid import uuid4

from fixctl.metrics import record
from fixctl.store import Record, Ticket, digest, git, read, require, settings, sha

LEVEL = {"unit": 1, "job": 1, "integration": 2, "api": 2, "ui": 3, "e2e": 3}


def criteria(repro: Path) -> dict[str, Record]:
    spec = read(repro / "ac.json")
    items = spec["items"]
    require(isinstance(items, list) and items, "Define acceptance criteria in ac.json")
    result: dict[str, Record] = {}
    for ac in items:
        require(isinstance(ac, dict), "Expected AC object")
        key = ac.get("id", "")
        require(
            isinstance(key, str) and re.fullmatch(r"AC-\d+", key) and key not in result,
            "Invalid or duplicate AC",
        )
        require(
            isinstance(ac.get("description"), str) and ac["description"].strip(), f"{key} needs a description"
        )
        require(ac.get("kind") in ("defect", "guard"), f"{key} requires defect or guard")
        require(
            not any(ac.get(k) for k in ("withdrawn", "unproven", "injected")), f"{key} requires direct proof"
        )
        level = ac.get("required_level") or ac.get("level", "unit")
        require(level in LEVEL and ac.get("level", level) in LEVEL, f"{key} unknown proof level")
        require(LEVEL[level] >= LEVEL[ac.get("level", level)], f"{key} cannot downgrade required proof")
        if LEVEL[level] == 3 or ac.get("submission") or ac.get("role"):
            require(
                LEVEL[level] == 3 and ac.get("scenario") and ac.get("role"),
                f"{key} needs a UI scenario and role",
            )
        controls = ac.get("controls", [])
        require(
            isinstance(controls, list) and all(isinstance(c, str) and c.strip() for c in controls),
            "Invalid controls",
        )
        result[key] = ac
    require(any(a["kind"] == "defect" for a in result.values()), "At least one defect AC is required")
    return result


def check_row(ac: Record, row: Record, side: str, folder: Path) -> None:
    key = ac["id"]
    expected = "fail" if side == "base" and ac["kind"] == "defect" else "pass"
    require(row.get("status") == expected, f"{key} on {side} expected {expected}")
    level = row.get("level", "unit")
    required = ac.get("required_level") or ac.get("level", "unit")
    require(LEVEL.get(level, 0) >= LEVEL[required], f"{key} needs {required} proof")
    require(not ac.get("scenario") or row.get("scenario") == ac["scenario"], f"{key} wrong scenario")
    for control in ac.get("controls", []):
        require(row.get("controls", {}).get(control) is True, f"{key} missing control {control}")
    if LEVEL[level] < 3:
        return
    ui = row.get("ui", {})
    require(
        isinstance(ui, dict) and ui.get("mode") == "live" and ui.get("side") == side,
        "Missing live UI evidence",
    )
    require(
        all(isinstance(ui.get(k), str) and ui[k].strip() for k in ("role", "action", "outcome")),
        "Incomplete UI interaction",
    )
    require(ui["role"] == ac.get("role", ui["role"]), "Wrong UI role")
    require(re.fullmatch(r"/(?!/)[^?#\s]*", ui.get("page", "")), "Missing or unsanitized UI page")
    if ac.get("submission") or ui.get("submission"):
        require(ui.get("network") is True and ui.get("persisted") is True, "Submission was not confirmed")
    name = ui.get("capture", "")
    require(re.fullmatch(r"[\w-]+\.png", name), "Invalid capture name")
    path = folder / name
    image_hash = sha(path)
    require(ui.get("sha256", image_hash) == image_hash, "Wrong capture digest")
    with path.open("rb") as f:
        require(f.read(16) == b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "Invalid PNG")
        f.seek(-12, 2)
        require(f.read() == b"\0\0\0\0IEND\xaeB`\x82", "Incomplete PNG")


def observations(
    folder: Path, acs: dict[str, Record], side: str, captures: Record | None = None
) -> dict[str, str]:
    log = folder / "ac.jsonl"
    require(log.is_file() and not log.is_symlink(), "Expected JSONL in FIXCTL_AC_LOG")
    statuses = {}
    for line in log.read_text().splitlines():
        row = json.loads(line)
        require(isinstance(row, dict), "Expected observation object")
        key = row.get("ac")
        require(key in acs and key not in statuses, "Unexpected or duplicate observation")
        check_row(acs[key], row, side, folder)
        statuses[key] = row["status"]
        if captures is not None and row.get("level") in ("ui", "e2e"):
            name = row["ui"]["capture"]
            captures[key] = dict(
                file=name, sha256=sha(folder / name), role=row["ui"]["role"], scenario=row.get("scenario")
            )
    require(acs.keys() == statuses.keys(), f"Missing observations for {sorted(acs.keys() - statuses.keys())}")
    return statuses


def execute(argv: list[str], cwd: Path, env: dict[str, str], timeout: int, log: Path) -> int:
    with (
        log.open("xb") as output,
        subprocess.Popen(
            argv, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT, start_new_session=True
        ) as proc,
    ):

        def stop_group():
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)

        alarm = Timer(timeout, stop_group)
        alarm.start()
        try:
            code = proc.wait()
            if code == -signal.SIGKILL:
                raise subprocess.TimeoutExpired(argv, timeout)
            return code
        finally:
            alarm.cancel()
            alarm.join()
            stop_group()


def checks(cfg: Record, repro: Path) -> list[tuple[str, str]]:
    commands = [(p.get("path", "."), p["test_cmd"]) for p in cfg.get("packages", []) if p.get("test_cmd")]
    if cfg.get("test_command"):
        commands.append((".", cfg["test_command"]))
    if (repro / "tests.sh").is_file():
        commands.append((".", 'bash "$FIXCTL_REPRO/tests.sh"'))
    require(commands, "Set test_command or supply artifacts/repro/tests.sh")
    return list(dict.fromkeys(commands))


def measure(t: Ticket, commit: str, side: str, cfg: Record, job: Record, index: int | None = None) -> Record:
    """Run a shared checkout (None), an isolated probe (-1), or a single test (>=0)."""
    started = time.monotonic()
    job.update(side=side, phase="inputs", ok=False)
    try:
        result = run_check(t, commit, side, cfg, job, index)
        job["ok"] = True
    finally:
        job["seconds"] = round(time.monotonic() - started, 3)
    return dict(result, seconds=job["seconds"])


def run_check(t: Ticket, commit: str, side: str, cfg: Record, job: Record, index: int | None) -> Record:
    repro = t.artifacts / "repro"
    acs = criteria(repro)
    commands = checks(cfg, repro)
    folder = t.artifacts / uuid4().hex
    folder.mkdir()
    job.update(run=folder.name, phase="checkout")
    probe = index is None or index == -1
    statuses: Record = {}
    captures: Record = {}
    timeout = int(cfg.get("verifier", {}).get("timeout_seconds", 300))
    require(timeout > 0, "Expected a positive verification timeout")
    env = dict(
        os.environ,
        FIXCTL_TICKET_DIR=str(t.path),
        FIXCTL_REPO_ROOT=str(t.root),
        FIXCTL_REPRO=str(repro),
        PYTHONDONTWRITEBYTECODE="1",
        FIXCTL_SIDE=side,
        FIXCTL_RUN_ID=folder.name,
        FIXCTL_CAPTURE_DIR=str(folder),
        FIXCTL_AC_LOG=str(folder / "ac.jsonl"),
    )

    def invoke(phase: str, argv: list[str], cwd: Path) -> int:
        log = folder / f"{phase}.log"
        job.update(phase=phase, log=str(log.relative_to(t.path)), exit=None)
        try:
            job["exit"] = execute(argv, cwd, env, timeout, log)
        except subprocess.TimeoutExpired:
            job["timeout"] = True
            raise
        return job["exit"]

    with tempfile.TemporaryDirectory() as tmp:
        checkout = Path(tmp) / folder.name
        git(t.root, "worktree", "add", "--detach", str(checkout), commit)
        try:
            setup = cfg.get("project", {}).get("worktree_setup_cmd")
            if setup:
                require(
                    invoke("setup", ["bash", "-c", setup], checkout) == 0,
                    "Setup failed",
                )
                require(not git(checkout, "status", "--porcelain"), "Setup changed the checkout")
            if probe:
                code = invoke("probe", ["bash", str(repro / "run.sh")], checkout)
                require(code == (1 if side == "base" else 0), f"Unexpected {side} exit {code}, see {folder}")
                statuses = observations(folder, acs, side, captures)
            if side == "fix":
                for i, (rel, cmd) in enumerate(commands):
                    if index is not None and i != index:
                        continue
                    cwd = (checkout / rel).resolve()
                    require(
                        cwd.is_relative_to(checkout.resolve()), "Project tests must run within the checkout"
                    )
                    require(
                        invoke(f"tests-{i}", ["bash", "-c", cmd], cwd) == 0,
                        f"Project tests failed in {rel}, see {folder}",
                    )
            require(
                git(checkout, "status", "--branch", "--porcelain=v2").splitlines()
                == [f"# branch.oid {commit}", "# branch.head (detached)"],
                "Verification changed checkout",
            )
            checked: Record = {}
            require(
                not probe or (observations(folder, acs, side, checked) == statuses and checked == captures),
                "Observations changed during tests",
            )
        finally:
            git(t.root, "worktree", "remove", "--force", str(checkout))
    return dict(
        commit=commit,
        run=folder.name,
        digest=digest(folder),
        acs=statuses,
        captures=captures,
    )


def valid(t: Ticket, side: Record, commit: str) -> bool:
    if side.get("commit") != commit or not re.fullmatch("[a-f0-9]{32}", side.get("run", "")):
        return False
    path = t.artifacts / side["run"]
    return (
        path.is_dir()
        and digest(path) == side["digest"]
        and all(valid(t, test, commit) for test in side.get("tests", []))
    )


def unchanged(t: Ticket, issue: Record, proof: Record) -> None:
    require(
        sha(t.root / ".fixctl.toml") == issue["config"],
        "Configuration changed. Inspect and restart with start --refresh",
    )
    if proof:
        require(
            proof["issue"] == issue["run"] and proof["oracle"] == digest(t.artifacts / "repro"),
            "Frozen oracle changed. Restore it or start --refresh",
        )


def subjects(result: Record):
    return {key: (v["role"], v["scenario"]) for key, v in result.get("captures", {}).items()}


def verify(t: Ticket, rerun: bool = False) -> None:
    issue = t.load("issue")
    proof = t.load("evidence")
    unchanged(t, issue, proof)
    head = t.check_head(issue["base"])
    cfg = settings(t.root)
    jobs: list[Record] = []
    started = time.monotonic()
    ok = False
    try:
        collect(t, issue, proof, head, cfg, rerun, jobs)
        ok = True
    finally:
        record(
            t,
            "verify",
            run=issue["run"],
            head=head,
            ok=ok,
            jobs=jobs,
            seconds=round(time.monotonic() - started, 3),
        )


def isolated_fix(t: Ticket, head: str, cfg: Record, prior: Record, jobs: list[Record]) -> Record:
    count = len(checks(cfg, t.artifacts / "repro"))
    parts = [prior, *prior.get("tests", [])]
    if len(parts) != count + 1:
        parts = [{} for _ in range(count + 1)]
    # Validate each receipt independently, including the probe when only a test log changed.
    parts[0] = {k: v for k, v in parts[0].items() if k != "tests"}
    missing = [i for i, part in enumerate(parts) if not valid(t, part, head)]
    for i in missing:
        parts[i] = {}
    workers = cfg["verifier"].get("workers", 1)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for i in missing:
            job: Record = {}
            jobs.append(job)
            futures[i] = pool.submit(measure, t, head, "fix", cfg, job, i - 1)
        errors = []
        for i, future in futures.items():
            try:
                parts[i] = future.result()
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                errors.append(exc)
    result = dict(parts[0], tests=parts[1:])
    if errors:
        # A partial set never counts as GREEN. Persist only after checking all inputs.
        issue = t.load("issue")
        proof = t.load("evidence")
        unchanged(t, issue, proof)
        require(t.head == head, "Commit changed during verification")
        t.pin("evidence", dict(proof, partial=result))
        raise errors[0]
    require(valid(t, result, head), "Verification artifacts changed")
    return result


def collect(
    t: Ticket, issue: Record, proof: Record, head: str, cfg: Record, rerun: bool, jobs: list[Record]
) -> None:
    if not proof:
        require((t.artifacts / "repro/run.sh").is_file(), "Missing artifacts/repro/run.sh")
        proof = dict(issue=issue["run"], oracle=digest(t.artifacts / "repro"))
    for side, commit in (("base", issue["base"]), ("fix", head)):
        if side == "fix" and head == issue["base"]:
            break
        if not rerun and valid(t, proof.get(side, {}), commit):
            continue
        # Invalidate first so a failed rerun cannot leave earlier approval spendable.
        proof.pop("supplements", None)
        prior = proof.pop("partial", None) or proof.get("fix", {})
        proof.pop("fix", None)
        proof.pop(side, None)
        if side == "fix" or t.load("evidence"):
            t.pin("evidence", proof)
        if side == "fix" and cfg.get("verifier", {}).get("isolated_checks"):
            proof[side] = isolated_fix(t, head, cfg, {} if rerun else prior, jobs)
        else:
            jobs.append({})
            proof[side] = measure(t, commit, side, cfg, jobs[-1])
        if side == "fix":
            require(
                subjects(proof["base"]) == subjects(proof["fix"]),
                "UI comparisons need matching criteria, roles and scenarios on both sides",
            )
        unchanged(t, issue, proof)
        require(t.head == head, "Commit changed during verification")
        t.pin("evidence", proof)
