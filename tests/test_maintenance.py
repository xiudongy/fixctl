"""Maintenance must preserve project-owned configuration and local edits."""

import json
from pathlib import Path

import pytest

from fixctl import __version__
from fixctl.cli import main
from fixctl.integrations import MANIFEST, templates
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


def test_setup_compatibility_and_project_sync(tmp_path, command):
    (tmp_path / ".fixctl.toml").write_text('version=1\ntest_command="touch forbidden"\n')
    (tmp_path / ".gitignore").write_text("build/")
    status = command("init", "--runtime", "codex")["diagnostics"]
    assert status["config_version"] == 1 and status["cli_version"] == __version__
    assert (tmp_path / ".gitignore").read_text().splitlines() == ["build/", ".fixctl/"]
    before = files(tmp_path)
    assert command("setup", "--runtime", "codex")["diagnostics"] == status
    assert "cli" not in command("update")
    assert files(tmp_path) == before and not (tmp_path / "forbidden").exists()


def test_sync_plan_and_local_edits(tmp_path, command):
    command("setup", "--runtime", "claude")
    command("setup", "--runtime", "codex")
    base = tmp_path / ".claude"
    custom = base / "agents/fixctl-reviewer.md"
    custom.write_text("local reviewer")
    role = base / "skills/fixctl/roles/fixer.md"
    role.unlink()
    skill = base / "skills/fixctl/SKILL.md"
    skill.write_text("previously installed template")
    manifest = read(base / MANIFEST)
    manifest["version"] = "0.0.1"
    manifest["files"]["skills/fixctl/SKILL.md"] = sha(skill)
    write(base / MANIFEST, manifest)
    hooks = base / "settings.json"
    data = read(hooks)
    data["permissions"] = {"allow": ["custom"]}
    del data["hooks"]["Stop"]
    write(hooks, data)
    before = files(tmp_path)
    status = command("doctor")
    assert status["runtime_files"] == ["codex"]
    assert "SYNC_RUNTIME" in status["warnings"]
    preview = command("update", "--dry-run")
    assert preview["diagnostics"] == status
    plan = preview["integrations"]["claude"]
    assert plan["version"] == "0.0.1" and plan["missing_hooks"] == ["Stop"]
    assert plan["customized"] == ["agents/fixctl-reviewer.md"]
    assert plan["files"] == {"skills/fixctl/SKILL.md": "replace", "skills/fixctl/roles/fixer.md": "create"}
    assert files(tmp_path) == before
    result = command("update")
    assert result["integrations"]["claude"] == plan
    assert result["diagnostics"]["runtime_files"] == ["claude", "codex"]
    assert not result["diagnostics"]["integrations"]["claude"]["needs_sync"]
    assert read(hooks)["permissions"] == data["permissions"]
    assert read(base / MANIFEST)["version"] == __version__
    assert skill.read_text() == templates("claude")[Path("skills/fixctl/SKILL.md")]
    assert role.is_file() and not (tmp_path / ".agents").exists()
    before = files(tmp_path)
    command("setup", "--runtime", "claude")
    command("update")
    assert files(tmp_path) == before and custom.read_text() == "local reviewer"


def test_legacy_templates_and_untracked_customization(tmp_path, command):
    base = tmp_path / ".codex"
    skill = base / "skills/fixctl/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("previous untracked skill")
    local = skill.with_name("rules.md")
    local.write_text("local")
    command("setup", "--runtime", "codex")
    assert skill.read_text() == "previous untracked skill"
    assert "REVIEW_CUSTOMIZATIONS" in command("doctor")["warnings"]
    command("update")
    assert local.read_text() == "local"


def test_invalid_runtime_blocks_all_writes(tmp_path, command):
    command("setup", "--runtime", "claude")
    command("setup", "--runtime", "codex")
    (tmp_path / ".claude/settings.json").unlink()
    (tmp_path / ".codex/hooks.json").write_text("{")
    before = files(tmp_path)
    assert "INVALID_RUNTIME" in command("doctor")["warnings"]
    command("update", ok=False)
    assert files(tmp_path) == before


def test_migration_required(tmp_path, command):
    (tmp_path / ".fixctl.toml").write_text("version=99")
    before = files(tmp_path)
    for action in ("doctor", "setup", "update"):
        assert command(action, ok=False)["code"] == "UNSUPPORTED_CONFIG"
    assert files(tmp_path) == before


@pytest.mark.parametrize("path", ["missing", "../outside", "/tmp"])
def test_only_configured_test_directories_are_checked(tmp_path, command, path):
    package = tmp_path / "packages/web"
    package.mkdir(parents=True)
    (package / "package.json").write_text("{")
    assert command("setup")["diagnostics"]["packages"] == []
    (tmp_path / ".fixctl.toml").write_text(
        f'version=2\n[[packages]]\npath="{path}"\ntest_cmd="touch forbidden"\n'
    )
    result = command("doctor")
    assert result["packages"] == [dict(path=path, valid=False)]
    assert "CHECK_PACKAGE_PATH" in result["warnings"]
    assert "CHECK_PACKAGE_MANIFEST" not in result["warnings"]


@pytest.mark.parametrize("runtime", ["claude", "codex", "antigravity"])
def test_update_repairs_reviewer(tmp_path, command, runtime):
    folder = {"claude": ".claude", "codex": ".codex", "antigravity": ".agents"}[runtime]
    command("setup", "--runtime", runtime)
    (tmp_path / folder / "skills/fixctl/roles/reviewer.md").unlink()
    assert not command("doctor")["runtime_files"]
    assert command("update")["diagnostics"]["runtime_files"] == [runtime]


def test_setup_rejects_linked_destination_before_writing(tmp_path, command):
    folder = tmp_path / ".claude"
    folder.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (folder / "skills").symlink_to(outside, target_is_directory=True)
    command("setup", "--runtime", "claude", ok=False)
    assert not (tmp_path / ".fixctl.toml").exists()
    assert not list(outside.iterdir())
