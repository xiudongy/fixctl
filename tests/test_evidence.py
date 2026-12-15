import base64
import os
import subprocess
import time

import pytest
from workload import cli, fix, fixture

from fixctl.decision import observe
from fixctl.proof import check_row, execute, observations
from fixctl.store import git, read, sha, write

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
AC = dict(id="AC-1", kind="defect", level="ui", role="member", scenario="cart", submission=True)


def ui_row() -> dict:
    return dict(
        ac="AC-1",
        level="ui",
        status="fail",
        scenario="cart",
        ui=dict(
            mode="live",
            role="member",
            action="pay",
            page="/cart",
            outcome="wrong sum",
            side="base",
            capture="result.png",
            network=True,
            persisted=True,
        ),
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("mode", "mock"),
        ("role", "admin"),
        ("action", ""),
        ("outcome", ""),
        ("side", "fix"),
        ("page", "/cart?id=1"),
        ("capture", "absent.png"),
        ("network", False),
        ("persisted", False),
        ("scenario", "other"),
        ("capture", "../result.png"),
        ("sha256", "old"),
        ("page", "//example.org"),
        ("level", "unit"),
    ],
)
def test_invalid_ui(tmp_path, key, value):
    (tmp_path / "result.png").write_bytes(base64.b64decode(PNG))
    row = ui_row()
    (row if key in row else row["ui"])[key] = value
    with pytest.raises(ValueError):
        check_row(AC, row, "base", tmp_path)


def test_valid_ui_and_capture_change(tmp_path):
    path = tmp_path / "result.png"
    path.write_bytes(base64.b64decode(PNG))
    row = ui_row()
    row["ui"]["sha256"] = sha(path)
    check_row(AC, row, "base", tmp_path)
    path.write_bytes(b"not an image")
    with pytest.raises(ValueError):
        check_row(AC, row, "base", tmp_path)


@pytest.mark.parametrize(
    "line",
    [
        "",
        "{}",
        "garbage",
        '{"ac":"AC-1","status":"pass"}',
        '{"ac":"AC-1","status":"skip"}',
        '{"ac":"AC-1","status":"fail"}\n' * 2,
    ],
)
def test_missing_duplicate_or_wrong_red(tmp_path, line):
    (tmp_path / "ac.jsonl").write_text(line)
    with pytest.raises(ValueError):
        observations(tmp_path, {"AC-1": dict(id="AC-1", kind="defect")}, "base")


@pytest.mark.parametrize("key", ["guard", "controls", "ac", "exit", "test", "missing", "worktree"])
def test_fail_closed(tmp_path, key):
    t = fixture(tmp_path)
    repro = t.artifacts / "repro"
    script = repro / "run.sh"
    data = read(repro / "ac.json")
    if key == "guard":
        script.write_text(script.read_text().replace('"status":"pass"', '"status":"fail"'))
    if key == "controls":
        data["items"][0]["controls"] = ["warm"]
    if key == "ac":
        data["items"] *= 2
    if key == "exit":
        script.write_text(script.read_text() + "\nexit 7\n")
        script.write_text(script.read_text().replace("set -eu", "set -u"))
    if key == "test":
        (repro / "tests.sh").write_text("exit 1")
    if key == "missing":
        (repro / "tests.sh").unlink()
    if key == "worktree":
        script.write_text("touch untracked\n" + script.read_text())
    write(repro / "ac.json", data)
    cli(t, "verify", ok=key == "test")
    if key == "test":
        fix(t)
        cli(t, "verify", ok=False)
    assert not t.load("evidence").get("fix")
    cli(t, "publish", ok=False)
    assert git(t.root, "worktree", "list", "--porcelain").count("worktree ") == 2


def test_failed_rerun_revokes_ready(tmp_path):
    t = fixture(tmp_path)
    script = t.artifacts / "repro/run.sh"
    script.write_text('test ! -f "$FIXCTL_TICKET_DIR/artifacts/broken" || exit 2\n' + script.read_text())
    cli(t, "verify")
    fix(t)
    cli(t, "verify", "--review")
    (t.artifacts / "broken").touch()
    cli(t, "verify", "--rerun", ok=False)
    assert observe(t)["task"] == "investigate"
    cli(t, "publish", ok=False)
    script.write_text("exit 0")
    cli(t, "verify", ok=False)


def test_probe_timeout_stops_descendants(tmp_path):
    with pytest.raises(subprocess.TimeoutExpired):
        execute(
            ["bash", "-c", "(sleep 2 && touch late) & wait"], tmp_path, dict(os.environ), 1, tmp_path / "log"
        )
    time.sleep(1.3)
    assert not (tmp_path / "late").exists()


def test_refresh_archives_prior_records(tmp_path):
    t = fixture(tmp_path)
    cli(t, "verify")
    old = t.load("evidence")
    cli(t, "start", "--offline", "--refresh")
    assert observe(t)["task"] == "investigate"
    assert read(next(t.artifacts.glob("previous-*/evidence.json"))) == old
    assert (t.artifacts / old["base"]["run"] / "ac.jsonl").is_file()


def test_reviewer_command_changed(tmp_path):
    t = fixture(tmp_path)
    cli(t, "verify")
    fix(t)
    git(t.root, "config", "fixctl.reviewer", "never-run")
    cli(t, "verify", "--review", ok=False)
    assert observe(t)["task"] == "review"


def test_red_freezes_probe_without_requiring_four_text_fields(tmp_path):
    t = fixture(tmp_path)
    ac = t.artifacts / "repro/ac.json"
    spec = read(ac)
    spec.pop("investigation")
    write(ac, spec)
    cli(t, "verify")
    assert observe(t)["task"] == "fix"
    spec["investigation"] = "different cause"
    write(ac, spec)
    cli(t, "next", ok=False)


def test_repeated_project_commands_run_once_per_directory(tmp_path):
    cmd = 'echo "$PWD" >> "$FIXCTL_TICKET_DIR/checks"'
    t = fixture(
        tmp_path,
        f"""test_command = '{cmd}'
[[packages]]
path = "."
test_cmd = '{cmd}'
[[packages]]
path = "lib"
test_cmd = '{cmd}'
""",
    )
    cli(t, "verify")
    fix(t)
    (t.wt / "lib").mkdir()
    (t.wt / "lib/code.py").touch()
    git(t.wt, "add", "lib/code.py")
    git(t.wt, "commit", "-m", "package")
    cli(t, "verify")
    paths = (t.path / "checks").read_text().splitlines()
    assert len(paths) == 2 and paths[1] == paths[0] + "/lib"
    folder = t.artifacts / t.load("evidence")["fix"]["run"]
    assert len(list(folder.glob("tests-*.log"))) == 3  # includes tests.sh


def test_png_publication_rejects_hidden_metadata():
    import zlib

    from fixctl.screenshots import check_png

    data = base64.b64decode(PNG)
    check_png(data)
    meta = b"tEXtAuthor\x00private"
    chunk = (len(meta) - 4).to_bytes(4, "big") + meta + zlib.crc32(meta).to_bytes(4, "big")
    for bad in (data[:33] + chunk + data[33:], data + b"trailing", data[:-3], data[:-6] + b"x" + data[-5:]):
        with pytest.raises(ValueError):
            check_png(bad)
