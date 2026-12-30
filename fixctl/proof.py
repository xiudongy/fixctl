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
from collections.abc import Callable
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Timer
from uuid import uuid4

from fixctl import native
from fixctl.errors import Blocked, diagnostic
from fixctl.events import active, record
from fixctl.store import Record, Ticket, digest, git, read, require, settings, sha, snapshot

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
    require(
        isinstance(level, str) and LEVEL.get(level, 0) >= LEVEL[required], f"{key} needs {required} proof"
    )
    require(not ac.get("scenario") or row.get("scenario") == ac["scenario"], f"{key} wrong scenario")
    controls = row.get("controls", {})
    for control in ac.get("controls", []):
        require(
            isinstance(controls, dict) and controls.get(control) is True, f"{key} missing control {control}"
        )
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
    page = ui.get("page")
    require(isinstance(page, str) and re.fullmatch(r"/(?!/)[^?#\s]*", page), "Missing or unsanitized UI page")
    if ac.get("submission") or ui.get("submission"):
        require(ui.get("network") is True and ui.get("persisted") is True, "Submission was not confirmed")
    name = ui.get("capture", "")
    require(isinstance(name, str) and re.fullmatch(r"[\w-]+\.png", name), "Invalid capture name")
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
        require(
            isinstance(key, str) and key in acs and key not in statuses, "Unexpected or duplicate observation"
        )
        check_row(acs[key], row, side, folder)
        statuses[key] = row["status"]
        if captures is not None and row.get("level") in ("ui", "e2e"):
            name = row["ui"]["capture"]
            captures[key] = dict(
                file=name, sha256=sha(folder / name), role=row["ui"]["role"], scenario=row.get("scenario")
            )
    require(acs.keys() == statuses.keys(), f"Missing observations for {sorted(acs.keys() - statuses.keys())}")
    return statuses


def execute(
    argv: list[str], cwd: Path, env: dict[str, str], timeout: int, log: Path, cancel: Event | None = None
) -> int:
    if cancel and cancel.is_set():
        raise CancelledError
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
            # SIGINT reaches the controller, not the worker's separate process group.
            while cancel and proc.poll() is None:
                if cancel.wait(0.05) and proc.poll() is None:
                    raise CancelledError
            code = proc.wait()
            if code == -signal.SIGKILL:
                raise subprocess.TimeoutExpired(argv, timeout)
            return code
        finally:
            alarm.cancel()
            alarm.join()
            stop_group()


type Command = tuple[int, str, str]


@dataclass(frozen=True)
class Check:
    probe: bool
    tests: tuple[Command, ...] = ()
    cancel: Event | None = None
    native_probe: bool = False


def project_commands(cfg: Record) -> list[tuple[str, str]]:
    commands = [(p.get("path", "."), p["test_cmd"]) for p in cfg.get("packages", []) if p.get("test_cmd")]
    if cfg.get("test_command"):
        commands.append((".", cfg["test_command"]))
    return commands


def checks(cfg: Record, files: frozenset[str]) -> tuple[Command, ...]:
    commands = project_commands(cfg)
    if "tests.sh" in files:
        commands.append((".", 'bash "$FIXCTL_REPRO/tests.sh"'))
    if not commands:
        raise Blocked(
            "NO_PROJECT_TESTS",
            "No regression command",
            "Supply artifacts/repro/tests.sh before RED or set test_command and refresh.",
        )
    return tuple((i, rel, cmd) for i, (rel, cmd) in enumerate(dict.fromkeys(commands)))


def measure(t: Ticket, commit: str, side: str, cfg: Record, job: Record, check: Check) -> Record:
    """Run exactly the probe and commands assigned to this checkout."""
    if check.cancel and check.cancel.is_set():
        raise CancelledError
    job.update(side=side, phase="inputs", ok=False, started=time.time(), commit=commit)
    try:
        if check.cancel:
            require(t.head == commit, "Commit changed while waiting for an isolated worker")
        result = run_check(t, commit, side, cfg, job, check)
        job["ok"] = True
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        if check.cancel:
            check.cancel.set()
        job["error"] = diagnostic(exc)["code"]
        raise
    return result


@contextlib.contextmanager
def detached_checkout(root: Path, commit: str, name: str):
    """Share the checkout lifecycle and cleanliness check across doctor and verify."""
    with tempfile.TemporaryDirectory() as tmp:
        checkout = Path(tmp).resolve() / name
        git(root, "worktree", "add", "--detach", str(checkout), commit)
        try:
            yield checkout
            require(
                git(checkout, "status", "--branch", "--porcelain=v2").splitlines()
                == [f"# branch.oid {commit}", "# branch.head (detached)"],
                "Verification changed checkout",
            )
        finally:
            git(root, "worktree", "remove", "--force", str(checkout))


def check_environment(root: Path, side: str, run_id: str) -> dict[str, str]:
    return dict(
        os.environ,
        FIXCTL_REPO_ROOT=str(root),
        FIXCTL_SIDE=side,
        FIXCTL_RUN_ID=run_id,
        PYTHONDONTWRITEBYTECODE="1",
    )


def run_check(t: Ticket, commit: str, side: str, cfg: Record, job: Record, check: Check) -> Record:
    repro = t.artifacts / "repro"
    spec = native.specification(repro) if check.native_probe else None
    acs = {}
    if spec:
        acs["AC-1"] = dict(id="AC-1", kind="defect", level="unit")
    elif check.probe:
        acs = criteria(repro)
    folder = t.artifacts / uuid4().hex
    folder.mkdir()
    job.update(run=folder.name, phase="checkout")
    statuses: Record = {}
    captures: Record = {}
    timeout = cfg.get("verifier", {}).get("timeout_seconds", 300)
    recovery = f"fixctl next {t.id} --failed"
    env = check_environment(t.root, side, folder.name)
    env.update(
        FIXCTL_TICKET_DIR=str(t.path),
        FIXCTL_REPRO=str(repro),
        FIXCTL_CAPTURE_DIR=str(folder),
        FIXCTL_AC_LOG=str(folder / "ac.jsonl"),
    )

    def invoke(phase: str, argv: list[str], cwd: Path) -> int:
        log = folder / f"{phase}.log"
        job.update(phase=phase, log=str(log.relative_to(t.path)), exit=None)
        try:
            fields = ("attempt", "started", "side", "phase", "run")
            active(t, head=commit, **{key: job[key] for key in fields})
            job["exit"] = execute(argv, cwd, env, timeout, log, check.cancel)
        except subprocess.TimeoutExpired:
            job["timeout"] = True
            raise
        return job["exit"]

    with detached_checkout(t.root, commit, folder.name) as checkout:
        setup = cfg.get("project", {}).get("worktree_setup_cmd")
        if setup:
            if invoke("setup", ["bash", "-c", setup], checkout) != 0:
                raise Blocked("SETUP_FAILED", "Setup failed", recovery)
            require(not git(checkout, "status", "--porcelain"), "Setup changed the checkout")
        if check.probe:
            argv = ["bash", str(repro / "run.sh")]
            if spec:
                argv = native.prepare(spec, repro, checkout, folder, side, env, cfg.get("verifier", {}))
            pytest_probe = spec and spec["runner"] == "pytest"
            try:
                code = invoke("probe", argv, checkout)
            except (FileNotFoundError, PermissionError) as exc:
                if pytest_probe:
                    raise native.pytest_unavailable() from exc
                raise
            if pytest_probe and code == native.PYTEST_IMPORT_ERROR:
                raise native.pytest_unavailable()
            if code != (1 if side == "base" else 0):
                raise Blocked("PROBE_EXIT", f"Unexpected {side} exit {code}, see {folder}", recovery)
            try:
                if spec:
                    native.collect(spec, repro, checkout, folder, side)
                statuses = observations(folder, acs, side, captures)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise Blocked("INVALID_OBSERVATION", str(exc), recovery) from exc
        for i, rel, cmd in check.tests:
            cwd = (checkout / rel).resolve()
            require(cwd.is_relative_to(checkout.resolve()), "Project tests must run within the checkout")
            if invoke(f"tests-{i}", ["bash", "-c", cmd], cwd) != 0:
                message = f"Project tests failed in {rel}, see {folder}"
                raise Blocked("TEST_FAILED", message, recovery + " --explain")
            require((folder / f"tests-{i}.log").is_file(), f"Missing test log for {rel}")
        checked: Record = {}
        require(
            not check.probe or (observations(folder, acs, side, checked) == statuses and checked == captures),
            "Observations changed during tests",
        )
    return dict(commit=commit, run=folder.name, digest=digest(folder), acs=statuses, captures=captures)


def valid(
    t: Ticket,
    side: Record,
    commit: str,
    *,
    test: int | None = None,
    digest_of: Callable[[Path], str] = digest,
) -> bool:
    if side.get("commit") != commit or not re.fullmatch("[a-f0-9]{32}", side.get("run", "")):
        return False
    path = t.artifacts / side["run"]
    if not path.is_dir() or digest_of(path) != side["digest"]:
        return False
    if test is not None:
        return (path / f"tests-{test}.log").is_file()
    if "tests" not in side:
        return True
    tests = side["tests"]
    return side.get("test_count") == len(tests) and all(
        valid(t, part, commit, test=i, digest_of=digest_of) for i, part in enumerate(tests)
    )


def unchanged(t: Ticket, issue: Record, proof: Record) -> frozenset[str]:
    refresh = f"fixctl start {t.id} --refresh" + (" --offline" if issue["offline"] else "")
    if sha(t.root / ".fixctl.toml") != issue["config"]:
        raise Blocked("CONFIG_CHANGED", "Configuration changed. Inspect before refresh", refresh)
    if proof:
        oracle, files = snapshot(t.artifacts / "repro")
        if proof["issue"] != issue["run"] or proof["oracle"] != oracle:
            raise Blocked(
                "ORACLE_CHANGED", "Frozen oracle changed. Restore it or inspect before refresh", refresh
            )
        return files
    return frozenset()


def subjects(result: Record):
    return {key: (v["role"], v["scenario"]) for key, v in result.get("captures", {}).items()}


def parts_for(prior: Record, count: int) -> list[Record]:
    if prior.get("test_count") != count or len(prior.get("tests", [])) != count:
        return [{} for _ in range(count + 1)]
    probe = {k: v for k, v in prior.items() if k not in ("tests", "test_count")}
    return [probe, *prior.get("tests", [])]


def plan(
    t: Ticket,
    issue: Record,
    proof: Record,
    head: str,
    isolated: bool,
    count: int,
    rerun: bool = False,
    digest_of: Callable[[Path], str] = digest,
) -> list[Record]:
    """The verifier and next --explain share this exact reuse decision."""
    rows: list[Record] = []

    def add(name: str, receipt: Record, commit: str, test: int | None = None) -> None:
        if rerun:
            reason = "forced"
        elif rows and not rows[0]["reuse"]:
            reason = "base_required"
        elif not receipt:
            reason = "no_receipt"
        elif receipt.get("commit") != commit:
            reason = "commit_changed"
        elif not valid(t, receipt, commit, test=test, digest_of=digest_of):
            reason = "artifact_invalid"
        else:
            reason = "current"
        rows.append(dict(check=name, reuse=reason == "current", reason=reason))

    add("base", proof.get("base", {}), issue["base"])
    if head != issue["base"]:
        if isolated:
            prior = proof.get("partial") or proof.get("fix", {})
            for i, part in enumerate(parts_for(prior, count)):
                add(f"tests-{i - 1}" if i else "fix", part, head, i - 1 if i else None)
        else:
            add("fix_and_tests", proof.get("fix", {}), head)
    return rows


def prepare_inputs(
    t: Ticket, issue: Record, proof: Record, cfg: Record, files: frozenset[str]
) -> tuple[Record, tuple[Command, ...]]:
    """Validate new inputs before planning. Only verify can pin the resulting proof."""
    if not proof:
        repro = t.artifacts / "repro"
        oracle, files = snapshot(repro)
        proof = dict(issue=issue["run"], oracle=oracle)
        if "native.json" in files:
            require(not {"run.sh", "ac.json"} & files, "Choose either native.json or a shell probe")
            regression = native.specification(repro)
            proof["regression"] = {k: regression[k] for k in ("file", "runner", "test")}
        elif "run.sh" not in files or "ac.json" not in files:
            raise Blocked(
                "MISSING_PROBE",
                "Missing regression probe",
                "Supply run.sh and ac.json or native.json in artifacts/repro/.",
            )
        else:
            criteria(repro)
    return proof, checks(cfg, files)


def explain(
    t: Ticket,
    issue: Record,
    proof: Record,
    head: str,
    files: frozenset[str],
    digest_of: Callable[[Path], str],
) -> Record:
    cfg = settings(t.root)
    isolated = cfg.get("verifier", {}).get("isolated_checks", False)
    try:
        proof, commands = prepare_inputs(t, issue, proof, cfg, files)
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        return dict(blocker=diagnostic(exc))
    return dict(
        mode="isolated" if isolated else "shared",
        probe="native" if "regression" in proof else "shell",
        tests=[dict(check=f"tests-{i}", directory=rel) for i, rel, _ in commands],
        plan=plan(t, issue, proof, head, isolated, len(commands), digest_of=digest_of),
    )


def verify(t: Ticket, rerun: bool = False) -> None:
    issue = t.load("issue")
    proof = t.load("evidence")
    files = unchanged(t, issue, proof)
    head = t.check_head(issue["base"])
    cfg = settings(t.root)
    jobs: list[Record] = []
    attempt = uuid4().hex
    started = time.monotonic()
    ok = False
    isolated = cfg.get("verifier", {}).get("isolated_checks", False)
    active(t, attempt=attempt, phase="inputs", head=head)
    error = None
    try:
        proof, commands = prepare_inputs(t, issue, proof, cfg, files)
        decisions = plan(t, issue, proof, head, isolated, len(commands), rerun)
        native_probe = "regression" in proof

        def job() -> Record:
            row: Record = dict(attempt=attempt, phase="queued", ok=False)
            jobs.append(row)
            return row

        for side, commit in (("base", issue["base"]), ("fix", head)):
            if side == "fix" and head == issue["base"]:
                break
            reuse = decisions[0]["reuse"] if side == "base" else all(d["reuse"] for d in decisions[1:])
            # The plan checked all receipts. Partial results still need final validation and pinning.
            if reuse and side in proof:
                continue
            # Never spend a previous approval during a rerun, even if interrupted.
            proof.pop("supplements", None)
            prior = proof.pop("partial", None) or proof.get("fix", {})
            proof.pop("fix", None)
            proof.pop(side, None)
            if side == "fix" or t.load("evidence"):
                t.pin("evidence", proof)
            if side == "fix" and isolated:
                parts = parts_for(prior, len(commands))
                for i, d in enumerate(decisions[1:]):
                    if not d["reuse"]:
                        parts[i] = {}
                proof[side] = isolated_fix(t, issue, proof, head, cfg, parts, commands, job, native_probe)
            else:
                check = Check(True, commands if side == "fix" else (), native_probe=native_probe)
                proof[side] = measure(t, commit, side, cfg, job(), check)
            if side == "fix":
                require(
                    subjects(proof["base"]) == subjects(proof["fix"]),
                    "UI comparisons need matching criteria, roles and scenarios on both sides",
                )
            unchanged(t, issue, proof)
            require(t.head == head, "Commit changed during verification")
            require(valid(t, proof[side], commit), "Verification artifacts changed")
            t.pin("evidence", proof)
            record(t, "red" if side == "base" else "green", run=issue["run"], head=commit)
        ok = True
    except KeyboardInterrupt:
        error = "INTERRUPTED"
        raise
    except (ValueError, OSError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as exc:
        error = diagnostic(exc)["code"]
        raise
    finally:
        record(
            t,
            "verify",
            run=issue["run"],
            head=head,
            ok=ok,
            error=error,
            jobs=[job for job in jobs if "error" in job],
            phase="inputs" if not jobs else "verification",
            seconds=round(time.monotonic() - started, 3),
        )


def isolated_fix(
    t: Ticket,
    issue: Record,
    proof: Record,
    head: str,
    cfg: Record,
    parts: list[Record],
    commands: tuple[Command, ...],
    job: Callable[[], Record],
    native_probe: bool,
) -> Record:
    cancel = Event()
    checks_to_run = [
        Check(True, cancel=cancel, native_probe=native_probe),
        *(Check(False, (cmd,), cancel) for cmd in commands),
    ]

    def receipts() -> Record:
        return dict(parts[0], tests=parts[1:], test_count=len(commands))

    def checkpoint() -> None:
        # A partial set cannot authorize review. Only the controller writes under the ticket lock.
        unchanged(t, issue, proof)
        require(t.head == head, "Commit changed during verification")
        t.pin("evidence", dict(proof, partial=receipts()))

    failure = None
    if any(parts):
        checkpoint()
    with ThreadPoolExecutor(max_workers=cfg["verifier"].get("workers", 1)) as pool:
        try:
            futures = {
                pool.submit(measure, t, head, "fix", cfg, job(), check): i
                for i, check in enumerate(checks_to_run)
                if not parts[i]
            }
            for future in as_completed(futures):
                try:
                    parts[futures[future]] = future.result()
                except CancelledError:
                    continue  # The worker that signalled cancellation reports the cause.
                except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                    failure = failure or exc
                else:
                    # Another running setup may be replacing an input. Never pin an
                    # inconsistent snapshot. Both final paths recheck without suppression.
                    with contextlib.suppress(Blocked, FileNotFoundError):
                        checkpoint()
        except BaseException:
            cancel.set()
            pool.shutdown(wait=True, cancel_futures=True)
            raise
    if failure:
        if any(parts):
            checkpoint()
        raise failure
    return receipts()
