from pathlib import Path

from test_v4_adaptive_kernel import _init_adaptive_repo, _write_repro_script

from fixctl.cli import main
from fixctl.core.config import load_config
from fixctl.core.state import TicketStore


def ui_script(observation: str) -> str:
    # Structural fixture for receipt validation. No live browser claim.
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    return (
        f"""python3 -c 'import base64,sys; sys.stdout.buffer.write(base64.b64decode("{png}"))' """
        '> "$FIXCTL_CAPTURE_DIR/result.png"\n'
        f"""echo '{observation}' >> "$FIXCTL_AC_LOG"\nexit 1\n"""
    )


def prepare(tmp_path: Path, options: str = "", mode: str = "worktree") -> tuple[Path, TicketStore]:
    repo = _init_adaptive_repo(tmp_path, verifier_mode=mode)
    config = repo / ".fixctl.toml"
    config.write_text(config.read_text().replace("[verifier]", "[verifier]\n" + options))
    assert main(["--repo", str(repo), "intake", "GH-8"]) == 0
    store = TicketStore("GH-8", load_config(repo).tickets_root)
    _write_repro_script(store)
    store.write_json("ac.json", {"items": [{"id": "AC-1", "kind": "defect", "description": "sum"}]})
    return repo, store


def test_large_facts_are_indexed_and_evidence_retained(tmp_path: Path, capsys):
    repo, store = prepare(tmp_path)
    store.path("facts.md").write_text("复现数据\n" * 2000)
    run = store.path("repro/run.sh")
    run.write_text("echo actual=-1 expected=5\n" + run.read_text())
    cmd = ["--repo", str(repo)]
    assert main([*cmd, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*cmd, "done", "GH-8", "repro"]) == 0
    assert len(store.path("facts.md").read_text().splitlines()) == 2000
    assert len(store.path("facts-index.md").read_bytes()) < 6000
    assert "facts-index.md" in str(store.read().last_gate("repro"))
    base = store.read_json("verify.json")["base"]
    assert "actual=-1" in store.path(base["log"]).read_text()
    capsys.readouterr()
    assert main([*cmd, "summary", "GH-8", "--ac", "AC-1"]) == 0
    assert base["log"] in capsys.readouterr().out


def test_broken_shell_is_never_a_defect_red(tmp_path: Path):
    repo, store = prepare(tmp_path)
    store.path("repro/run.sh").write_text("exit 127")
    cmd = ["--repo", str(repo)]
    assert main([*cmd, "verify", "GH-8", "--side", "base"]) == 1
    assert main([*cmd, "done", "GH-8", "repro"]) == 1
    assert store.read_json("verify.json")["base"]["ran"] is False


def test_isolated_recovery_once_and_cleanup(tmp_path: Path):
    options = """
isolated = true
recover_once = true
up = "echo up >> $FIXCTL_TICKET_DIR/history"
health = "test -f $FIXCTL_TICKET_DIR/recovered"
health_retries = 1
down = "touch $FIXCTL_TICKET_DIR/recovered && echo down >> $FIXCTL_TICKET_DIR/history"
"""
    repo, store = prepare(tmp_path, options, "ephemeral")
    assert main(["--repo", str(repo), "verify", "GH-8", "--side", "base"]) == 0
    base = store.read_json("verify.json")["base"]
    assert base["ran"] and base["lifecycle"]["torn_down"]
    assert store.path("history").read_text().splitlines() == ["up", "down", "up", "down"]
    assert store.path(base["previous_log"]).exists()


def test_isolated_parallel_and_serial_default(tmp_path: Path):
    import json

    for enabled in (False, True):
        repo, store = prepare(
            tmp_path / str(enabled), "isolated=true\nparallel_sides=true" if enabled else ""
        )
        run = store.path("repro/run.sh")
        run.write_text("sleep 0.3\n" + run.read_text())
        from fixctl.adapters.verifier import run_verification

        run_verification(store, store.read(), load_config(repo))
        data = [json.loads(row) for row in store.path("timing.jsonl").read_text().splitlines()]
        from datetime import datetime

        spans = [
            (datetime.fromisoformat(r["start"]).timestamp(), r["seconds"])
            for r in data
            if r["name"].endswith(".verify")
        ]
        assert len(spans) == 2
        assert (max(t for t, _ in spans) < min(t + d for t, d in spans)) == enabled


def test_recovery_and_parallelism_require_explicit_isolation(tmp_path: Path):
    import pytest

    repo = _init_adaptive_repo(tmp_path)
    conf = repo / ".fixctl.toml"
    orig = conf.read_text()
    for invalid in ("parallel_sides=true", "recover_once=true", 'isolated="false"\nparallel_sides=true'):
        conf.write_text(orig.replace("[verifier]", "[verifier]\n" + invalid))
        with pytest.raises(ValueError):
            load_config(repo)


def test_timeout_stops_child_before_recovery(tmp_path: Path):
    import os
    import time

    from fixctl.adapters.verifier import _run_shell

    if os.name == "posix":
        status, _ = _run_shell("sh -c 'sleep .25 && touch late' ; true", tmp_path, dict(os.environ), 0.05)
        assert status == 124
        time.sleep(0.35)
        assert not (tmp_path / "late").exists()


def test_reuse_published_setup_methods_only_with_matching_environment(tmp_path: Path):
    from fixctl.core.harvest import collect_harvest, method_hints
    from fixctl.core.state import GateRecord, TicketStore, utc_now

    repo, store = prepare(tmp_path)
    store.path("facts.md").write_text("Fixture: generate a cart with two items\nThe old root cause\n")
    cfg = load_config(repo)
    with store.transaction() as state:
        state.title = "Cart totals are stale"
        state.facts["verifier"] = "worktree"
        for step in ("verify", "publish"):
            state.gates.append(GateRecord(step, True, state.head_sha, utc_now()))
    collect_harvest(store)
    current = TicketStore("GH-9", cfg.tickets_root)
    with current.transaction() as s:
        s.title = "Cart totals round incorrectly"
    hints = method_hints(current, cfg)
    assert len(hints) == 1 and "GH-8" in hints[0] and "root cause" not in str(hints)
    assert not method_hints(
        current, load_config(_init_adaptive_repo(tmp_path / "other", verifier_mode="ephemeral"))
    )


def test_insufficient_or_stale_evidence_does_not_freeze_repro(tmp_path: Path):
    repo, store = prepare(tmp_path)
    args = ["--repo", str(repo)]
    ac = store.read_json("ac.json")
    ac["items"][0]["required_level"] = "ui"
    store.write_json("ac.json", ac)
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "done", "GH-8", "repro"]) == 1
    assert "requires ui proof" in str(store.read().last_gate("repro"))
    assert "ac_freeze" not in store.read().facts
    script = store.path("repro/run.sh")
    script.write_text(script.read_text().replace('"unit"', '"ui"'))
    assert main([*args, "done", "GH-8", "repro"]) == 1
    assert "inputs changed" in str(store.read().last_gate("repro"))
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "lint", "GH-8", "repro"]) == 1
    script.write_text(
        ui_script(
            '{"ac":"AC-1","status":"fail","level":"ui","ui":{"mode":"live","role":"user","side":"base",'
            '"page":"/","action":"add","outcome":"wrong sum","capture":"result.png"}}'
        )
    )
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert main([*args, "done", "GH-8", "repro"]) == 0


def test_uncommitted_regression_is_part_of_base_receipt(tmp_path: Path):
    repo, store = prepare(tmp_path)
    args = ["--repo", str(repo)]
    wt = Path(store.read().worktree)
    test = wt / "tests/new folder/test_case.py"
    test.parent.mkdir()
    test.write_text("assert False\n")
    store.path("repro/run.sh").write_text('python3 "tests/new folder/test_case.py"\n')
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    old = store.read_json("verify.json")
    assert old["base"]["overlaid_tests"] == ["tests/new folder/test_case.py"]
    assert main([*args, "lint", "GH-8", "repro"]) == 0
    test.write_text("assert True\n")
    assert main([*args, "done", "GH-8", "repro"]) == 1
    assert "ac_freeze" not in store.read().facts
    assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
    assert store.read_json("verify.json")["input_digest"] != old["input_digest"]
    assert main([*args, "done", "GH-8", "repro"]) == 1
