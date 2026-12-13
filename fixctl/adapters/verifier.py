"""Two-tier progressive verification backends: `worktree` (default) and `ephemeral` (containers/hooks)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shlex
import signal
import socket
import subprocess
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fixctl.core.acceptance import (
    ac_digest,
    check_scripts_digest,
    defect_digest,
    load_acs,
    parse_ac_jsonl,
)
from fixctl.core.config import FixctlConfig
from fixctl.core.evidence import input_digest, valid_log
from fixctl.core.git_ops import changed_files, is_test_file, run_git, run_worktree_setup
from fixctl.core.performance import measure
from fixctl.core.revise import can_reuse_base_proof
from fixctl.core.state import TicketState, TicketStore, utc_now
from fixctl.core.test_parser import parse_test_output


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _safe_compose_id(ticket: str, side: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", ticket.lower()).strip("-") or "ticket"
    return f"{slug}-{side}-{uuid.uuid4().hex[:6]}"


def _substitute(template: str, mapping: dict[str, str]) -> str:
    out = template
    for k, v in mapping.items():
        out = out.replace(k, v)
    return out


def _overlay_new_tests(
    fix_wt: Path, base_wt: Path, base_sha: str, head_sha: str, cfg: FixctlConfig
) -> list[str]:
    """Copy test files changed/added on `head` (or untracked/modified in `fix_wt` during repro) onto `base_wt`.

    Skips overlaying when `base..head` is a pure test-only fix (zero non-test files changed),
    because overwriting `base_wt`'s broken test with `head`'s fixed test would erase the defect on `base`.
    """
    candidates: set[str] = set()
    if head_sha and head_sha != base_sha:
        diff_files = changed_files(fix_wt, base_sha, head_sha)
        has_non_test = any(not is_test_file(rel, cfg.package_for_file(rel).test_globs) for rel in diff_files)
        if not has_non_test:
            return []
        candidates.update(diff_files)
    else:
        # During `repro`, new failing regression tests may live uncommitted in `fix_wt`
        status = run_git(fix_wt, "status", "--porcelain")
        if status.code == 0:
            for line in status.stdout.splitlines():
                if len(line) >= 4:
                    rel = line[3:].strip().strip('"')
                    if " -> " in rel:
                        rel = rel.split(" -> ", 1)[1]
                    candidates.add(rel)

    copied: list[str] = []
    for rel in sorted(candidates):
        pkg = cfg.package_for_file(rel)
        if not is_test_file(rel, pkg.test_globs):
            continue
        src = fix_wt / rel
        dst = base_wt / rel
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
            copied.append(rel)
    return copied


def _run_shell(cmd: str, cwd: Path, env: dict[str, str], timeout: float) -> tuple[int, str]:
    # On POSIX terminate the command group before cleanup can start a new environment.
    with subprocess.Popen(
        cmd,
        shell=True,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        start_new_session=os.name == "posix",
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            if os.name == "posix":
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
            proc.wait()
            output = (exc.stdout or b"") + (exc.stderr or b"")
            return 124, output.decode(errors="replace") + f"\ncommand timed out after {timeout}s"
        return proc.returncode, (stdout + (b"\n" + stderr if stderr else b"")).decode(errors="replace")


def _run_ephemeral_side(
    cfg: FixctlConfig,
    store: TicketStore,
    state: TicketState,
    wt: Path,
    side: str,
    ac_log: Path,
) -> dict[str, Any]:
    """Execute optional ephemeral lifecycle (`up` -> `health` -> checks -> guaranteed `down`)."""
    run_id = _safe_compose_id(state.ticket, side)
    port = _free_port()
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "FIXCTL_TICKET": state.ticket,
        "FIXCTL_TICKET_DIR": str(store.dir),
        "FIXCTL_RUN_ID": run_id,
        "FIXCTL_SIDE": side,
        "FIXCTL_WORKTREE": str(wt),
        "FIXCTL_PORT": str(port),
        "FIXCTL_AC_LOG": str(ac_log),
    }
    placeholders = {
        "{run_id}": run_id,
        "{port}": str(port),
        "{side}": side,
        "{ticket}": state.ticket,
        "{worktree}": shlex.quote(str(wt)),
    }

    lifecycle: dict[str, Any] = {
        "mode": cfg.verifier.mode,
        "run_id": run_id,
        "port": port,
        "torn_down": False,
    }
    log = store.path(f"logs/{run_id}.log")
    log.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    log.open("x").close()
    log.chmod(0o600)
    lifecycle["log"] = log.relative_to(store.dir).as_posix()
    broken = False

    def logged(stage: str, cmd: str, cwd: Path, env: dict[str, str], timeout: float) -> tuple[int, str]:
        nonlocal broken
        with measure(store, state, f"{side}.{stage}") as span:
            code, text = _run_shell(cmd, cwd, env, timeout)
            span["status"] = f"exit_{code}"
        if stage in {"test", "guards", "suite"} and (code < 0 or code >= 124):
            broken = True
        with log.open("a", encoding="utf-8") as output:
            output.write(f"--- {stage} exit={code} ---\n{text}\n")
        return code, text

    up_attempted = False
    try:
        if cfg.verifier.mode == "ephemeral" and cfg.verifier.up:
            # Mark attempted BEFORE running `up` so partial failures/timeouts still run `down`!
            up_attempted = True
            code_up, out_up = logged(
                "up",
                _substitute(cfg.verifier.up, placeholders),
                wt,
                env,
                timeout=cfg.verifier.timeout_seconds,
            )
            lifecycle["up_exit"] = code_up
            if code_up != 0:
                lifecycle["up_error"] = out_up[-500:]
                return {"ran": False, "lifecycle": lifecycle, "acs": {}, "suite": None}

            if cfg.verifier.health:
                healthy = False
                for attempt in range(max(1, cfg.verifier.health_retries)):
                    code_h, _ = logged(
                        "health", _substitute(cfg.verifier.health, placeholders), wt, env, timeout=15
                    )
                    if code_h == 0:
                        healthy = True
                        break
                    if attempt + 1 < cfg.verifier.health_retries:
                        time.sleep(cfg.verifier.health_interval_seconds)
                lifecycle["healthy"] = healthy
                if not healthy:
                    return {"ran": False, "lifecycle": lifecycle, "acs": {}, "suite": None}

        run_script = store.path("repro/run.sh")
        guards_script = store.path("proof/guards.sh")
        suite_summary: dict[str, Any] | None = None
        script_exit = 0
        script_output = ""

        if run_script.is_file():
            script_exit, script_output = logged(
                "test",
                f"bash {shlex.quote(str(run_script))}",
                wt,
                env,
                timeout=cfg.verifier.timeout_seconds,
            )
            if guards_script.is_file():
                g_exit, g_out = logged(
                    "guards",
                    f"bash {shlex.quote(str(guards_script))}",
                    wt,
                    env,
                    timeout=cfg.verifier.timeout_seconds,
                )
                script_output += ("\n--- guards ---\n" + g_out) if g_out else ""
                if g_exit != 0 and script_exit == 0:
                    script_exit = g_exit
        else:
            pkg_suites: list[dict[str, Any]] = []
            overall_ok = True
            with tempfile.TemporaryDirectory(prefix="fixctl-junit-") as jdir:
                for pkg in cfg.packages:
                    if not pkg.test_cmd:
                        continue
                    junit_file = Path(jdir) / f"{pkg.name}.xml"
                    pkg_cwd = wt if pkg.path in ("", ".") else (wt / pkg.path)
                    cmd = _substitute(
                        pkg.test_cmd,
                        {
                            **placeholders,
                            "{package_dir}": shlex.quote(str(pkg_cwd)),
                            "{junit}": shlex.quote(str(junit_file)),
                            "{files}": "",
                        },
                    )
                    code, out = logged("suite", cmd, pkg_cwd, env, timeout=cfg.verifier.timeout_seconds)
                    junit_target = (
                        (pkg_cwd / pkg.junit_path)
                        if pkg.junit_path and not junit_file.is_file()
                        else junit_file
                    )
                    parsed = parse_test_output(code, out, junit_target if junit_target.exists() else None)
                    pkg_suites.append({"package": pkg.name, "exit": code, **parsed.to_dict()})
                    if code != 0 or parsed.failed > 0 or parsed.errors > 0:
                        overall_ok = False
                suite_summary = {"packages": pkg_suites, "passed": overall_ok}
                script_exit = 0 if overall_ok else 1

        if broken:
            return {
                "ran": False,
                "lifecycle": lifecycle,
                "acs": {},
                "suite": suite_summary,
                "error": "verification command unavailable, interrupted or timed out",
            }
        measured = parse_ac_jsonl(ac_log)
        if ac_log.is_file():
            with log.open("ab") as output:
                output.write(b"\n--- AC observations ---\n" + ac_log.read_bytes())
        if not measured and store.path("ac.json").is_file():
            items, _ = load_acs(store)
            for ac in items:
                if ac.withdrawn or ac.unproven:
                    continue
                if ac.kind == "defect":
                    status = "pass" if script_exit == 0 else "fail"
                    measured[ac.id] = {"status": status, "level": "unit", "detail": f"exit={script_exit}"}
                else:
                    # Do NOT synthesize guard=fail from a defect failure on base; require explicit ac.jsonl for guards
                    if script_exit == 0:
                        measured[ac.id] = {"status": "pass", "level": "unit", "detail": "suite passed"}
                    else:
                        measured[ac.id] = {
                            "status": "missing",
                            "level": "unit",
                            "detail": "guard AC requires explicit ac.jsonl emission in repro/run.sh or proof/guards.sh",
                        }

        return {
            "ran": True,
            "at": utc_now(),
            "exit_code": script_exit,
            "output_tail": script_output[-1200:],
            "lifecycle": lifecycle,
            "suite": suite_summary,
            "acs": measured,
        }
    finally:
        if up_attempted and cfg.verifier.mode == "ephemeral" and cfg.verifier.down:
            code_down, out_down = logged(
                "down", _substitute(cfg.verifier.down, placeholders), wt, env, timeout=120
            )
            lifecycle["down_exit"] = code_down
            lifecycle["torn_down"] = code_down == 0
            if code_down != 0:
                lifecycle["down_error"] = out_down[-400:]


def _run_side(
    cfg: FixctlConfig, store: TicketStore, state: TicketState, wt: Path, side: str, ac_log: Path
) -> dict[str, Any]:
    with measure(store, state, f"{side}.verify") as span:
        result = _run_ephemeral_side(cfg, store, state, wt, side, ac_log)
        lifecycle = result["lifecycle"]
        if (
            cfg.verifier.isolated
            and cfg.verifier.recover_once
            and os.name == "posix"
            and lifecycle.get("torn_down")
            and (lifecycle.get("up_exit") != 0 or lifecycle.get("healthy") is False)
        ):
            # Retry startup once, only after our own previous environment has gone away.
            ac_log.unlink(missing_ok=True)
            result = _run_ephemeral_side(cfg, store, state, wt, side, ac_log)
            result["previous_log"] = lifecycle["log"]
        log = result["lifecycle"]["log"]
        result["log"] = log
        with store.path(log).open("rb") as data:
            result["log_sha256"] = hashlib.file_digest(data, "sha256").hexdigest()
        if not result["ran"]:
            span["status"] = "unavailable"
        return result


def run_verification(
    store: TicketStore,
    state: TicketState,
    cfg: FixctlConfig,
    *,
    side: str = "both",  # "base" | "fix" | "both"
) -> dict[str, Any]:
    """Execute frozen ACs on `base` and/or `fix`, reusing verified `base` evidence only when digests match."""
    items, _ = load_acs(store)
    a_digest = ac_digest(items) if items else ""
    d_digest = defect_digest(items) if items else ""
    s_digest = check_scripts_digest(store)
    prior = store.read_json("verify.json")

    inputs = input_digest(cfg, state)
    can_reuse = can_reuse_base_proof(
        prior,
        base_sha=state.base_sha,
        scripts_digest=s_digest,
        defect_digest=d_digest,
    ) and (
        prior.get("ac_digest") == a_digest
        and prior.get("input_digest") == inputs
        and valid_log(store, prior["base"])
        and (cfg.verifier.mode == "worktree" or bool(cfg.verifier.environment_id))
    )

    fix_wt = Path(state.worktree)
    record: dict[str, Any] = {
        "ticket": state.ticket,
        "base_sha": state.base_sha,
        "head_sha": state.head_sha,
        "mode": cfg.verifier.mode,
        "input_digest": inputs,
        "ac_digest": a_digest,
        "defect_digest": d_digest,
        "scripts_digest": s_digest,
        "at": utc_now(),
        "base": prior.get("base") if (side == "fix" and can_reuse) else None,
        "fix": None,
        "reused_base": side == "fix" and can_reuse,
    }

    with tempfile.TemporaryDirectory(prefix="fixctl-verify-") as td:
        tmp = Path(td)

        if side in ("base", "both"):
            if side == "both" and state.active_revision and can_reuse:
                record["base"] = prior["base"]
                record["reused_base"] = True
            else:
                base_wt = tmp / "base-wt"
                added = run_git(cfg.repo_root, "worktree", "add", "--detach", str(base_wt), state.base_sha)
                if added.code != 0:
                    raise RuntimeError(f"Failed to create detached base worktree: {added.stderr.strip()}")
                try:
                    if cfg.worktree_setup_cmd:
                        setup_res = run_worktree_setup(base_wt, cfg.repo_root, cfg.worktree_setup_cmd)
                        if setup_res.code != 0:
                            raise RuntimeError(
                                f"worktree_setup_cmd failed on detached base worktree: {setup_res.output[-400:]}"
                            )
                    overlaid = _overlay_new_tests(fix_wt, base_wt, state.base_sha, state.head_sha, cfg)
                    base_log = tmp / "base-ac.jsonl"
                    if side == "both" and cfg.verifier.isolated and cfg.verifier.parallel_sides:
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            pending = pool.submit(
                                _run_side, cfg, store, state, fix_wt, "fix", tmp / "fix-ac.jsonl"
                            )
                            base_res = _run_side(cfg, store, state, base_wt, "base", base_log)
                            record["fix"] = pending.result()
                    else:
                        base_res = _run_side(cfg, store, state, base_wt, "base", base_log)
                    base_res["overlaid_tests"] = overlaid
                    record["base"] = base_res
                finally:
                    run_git(cfg.repo_root, "worktree", "remove", "--force", str(base_wt))

        if side in ("fix", "both") and record["fix"] is None:
            fix_log = tmp / "fix-ac.jsonl"
            record["fix"] = _run_side(cfg, store, state, fix_wt, "fix", fix_log)

    store.write_json("verify.json", record)
    return record
