"""Maintenance must preserve project-owned configuration and local edits."""

import json

import pytest

from fixctl.cli import main
from fixctl.integrations import MANIFEST
from fixctl.store import git, read, sha, write


@pytest.fixture
def command(tmp_path, capsys):
    git(tmp_path, "init", "-b", "main")

    def invoke(*args, ok=True):
        assert main(["--repo", str(tmp_path), *args]) == (0 if ok else 1)
        capture = capsys.readouterr()
        return json.loads(capture.out if ok else capture.err)

    return invoke


def files(root):
    return {
        f: (f.stat().st_mtime_ns, f.read_bytes())
        for f in root.rglob("*")
        if f.is_file() and ".git" not in f.parts
    }


def test_read_only_doctor_and_setup(tmp_path, command):
    assert not command("doctor")["configured"]
    assert not files(tmp_path)
    (tmp_path / ".fixctl.toml").write_text('version=1\ntest_command="touch forbidden"\n')
    (tmp_path / ".gitignore").write_text("build/")
    command("init", "--runtime", "codex")
    before = files(tmp_path)
    assert command("doctor")["tests_configured"]
    command("setup", "--runtime", "codex")
    command("update")
    assert (tmp_path / ".gitignore").read_text().splitlines() == ["build/", ".fixctl/"]
    assert files(tmp_path) == before and not (tmp_path / "forbidden").exists()


@pytest.mark.parametrize(
    "runtime,folder,config",
    [
        ("claude", ".claude", "settings.json"),
        ("codex", ".codex", "hooks.json"),
        ("antigravity", ".agents", "hooks.json"),
    ],
)
def test_sync_preserves_local_files_and_repairs_reviewer(tmp_path, command, runtime, folder, config):
    base = tmp_path / folder
    skill = base / "skills/fixctl"
    skill.mkdir(parents=True)
    (skill / "rules.md").write_text("legacy")
    command("setup", "--runtime", runtime)
    (skill / "roles/fixer.md").write_text("custom")
    reviewer = skill / "roles/reviewer.md"
    reviewer.unlink()
    write(base / config, {"other": True})
    manifest = read(base / MANIFEST)
    template = skill / "SKILL.md"
    template.write_text("old template")
    manifest["files"]["skills/fixctl/SKILL.md"] = sha(template)
    write(base / MANIFEST, manifest)
    before = files(tmp_path)
    plan = command("update", "--dry-run")["integrations"]
    assert plan == command("doctor")["integrations"]
    assert plan[runtime]["missing_hooks"] and files(tmp_path) == before
    assert command("update")["integrations"] == plan
    assert reviewer.is_file() and template.read_text() != "old template"
    assert (skill / "rules.md").read_text() == "legacy" and (skill / "roles/fixer.md").read_text() == "custom"
    assert read(base / config)["other"]
    status = command("doctor")["integrations"][runtime]
    assert not status["needs_sync"]
    assert set(status["customized"]) == {"skills/fixctl/rules.md", "skills/fixctl/roles/fixer.md"}


def test_invalid_runtime_blocks_all_writes(tmp_path, command):
    command("setup", "--runtime", "claude")
    command("setup", "--runtime", "codex")
    (tmp_path / ".claude/settings.json").unlink()
    (tmp_path / ".codex/hooks.json").write_text("{")
    before = files(tmp_path)
    command("doctor", ok=False)
    command("update", ok=False)
    assert files(tmp_path) == before


def test_migration_required(tmp_path, command):
    (tmp_path / ".fixctl.toml").write_text("version=99")
    before = files(tmp_path)
    for action in ("doctor", "setup", "update"):
        assert command(action, ok=False)["code"] == "UNSUPPORTED_CONFIG"
    assert files(tmp_path) == before


def test_setup_rejects_linked_destination_before_writing(tmp_path, command):
    folder = tmp_path / ".claude"
    folder.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (folder / "skills").symlink_to(outside, target_is_directory=True)
    command("setup", "--runtime", "claude", ok=False)
    assert not (tmp_path / ".fixctl.toml").exists()
    assert not list(outside.iterdir())
