"""Maintenance must preserve project-owned configuration and local edits."""

import json
import sys
from pathlib import Path

import pytest

from fixctl import __version__, update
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


def test_setup_compatibility_and_manual_upgrade(tmp_path, command, monkeypatch):
    monkeypatch.setattr(update, "manager", lambda: None)
    (tmp_path / ".fixctl.toml").write_text('version=1\ntest_command="touch forbidden"\n')
    (tmp_path / ".gitignore").write_text("build/")
    status = command("init", "--runtime", "codex")["diagnostics"]
    assert status["config_version"] == 1 and status["cli_version"] == __version__
    assert (tmp_path / ".gitignore").read_text().splitlines() == ["build/", ".fixctl/"]
    before = files(tmp_path)
    assert command("setup", "--runtime", "codex")["diagnostics"] == status
    assert command("update")["cli"]["action"] == "manual"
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
    result = command("update", "--sync-only")
    assert result["integrations"]["claude"] == plan
    assert result["diagnostics"]["runtime_files"] == ["claude", "codex"]
    assert not result["diagnostics"]["integrations"]["claude"]["needs_sync"]
    assert read(hooks)["permissions"] == data["permissions"]
    assert read(base / MANIFEST)["version"] == __version__
    assert skill.read_text() == templates("claude")[Path("skills/fixctl/SKILL.md")]
    assert role.is_file() and not (tmp_path / ".agents").exists()
    before = files(tmp_path)
    command("setup", "--runtime", "claude")
    command("update", "--sync-only")
    assert files(tmp_path) == before and custom.read_text() == "local reviewer"


def test_legacy_templates_and_untracked_customization(tmp_path, command):
    base = tmp_path / ".codex"
    skill = base / "skills/fixctl/SKILL.md"
    skill.parent.mkdir(parents=True)
    current = templates("codex")[Path("skills/fixctl/SKILL.md")]
    skill.write_text(current.replace("fixctl doctor", "fixctl init --check"))
    local = skill.with_name("rules.md")
    local.write_text("local")
    command("setup", "--runtime", "codex")
    assert skill.read_text() == current
    assert "REVIEW_CUSTOMIZATIONS" in command("doctor")["warnings"]
    command("update", "--sync-only")
    assert local.read_text() == "local"


def test_invalid_runtime_blocks_all_writes(tmp_path, command):
    command("setup", "--runtime", "claude")
    command("setup", "--runtime", "codex")
    (tmp_path / ".claude/settings.json").unlink()
    (tmp_path / ".codex/hooks.json").write_text("{")
    before = files(tmp_path)
    assert "INVALID_RUNTIME" in command("doctor")["warnings"]
    command("update", "--sync-only", ok=False)
    assert files(tmp_path) == before


def test_migration_required(tmp_path, command):
    (tmp_path / ".fixctl.toml").write_text("version=99")
    before = files(tmp_path)
    for action in ("doctor", "setup", "update"):
        assert command(action, ok=False)["code"] == "UNSUPPORTED_CONFIG"
    assert files(tmp_path) == before


@pytest.mark.parametrize("owner", ["uv", "pipx"])
def test_manager_handoff(command, tmp_path, monkeypatch, owner):
    command("setup", "--runtime", "codex")
    (tmp_path / ".codex/hooks.json").unlink()
    monkeypatch.setattr(update, "manager", lambda: owner)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "fixctl"))
    calls = []

    def run(cwd, *args, **kwargs):
        calls.append(args)
        assert cwd != tmp_path
        if args[0] == sys.executable:
            assert args[1:] == ("-I", "-m", "fixctl", "--repo", str(tmp_path), "update", "--sync-only")
            return '{"diagnostics":{"cli_version":"next"}}'
        return str(tmp_path)

    monkeypatch.setattr(update, "run", run)
    assert command("update", "--dry-run")["cli"]["action"] == "upgrade"
    assert not calls
    result = command("update")
    assert calls[1][0] == owner and "upgrade" in calls[1] and calls[1][-1] == "fixctl"
    assert result["diagnostics"]["cli_version"] == "next"
    assert not (tmp_path / ".codex/hooks.json").exists()


@pytest.mark.parametrize("failure", ["UPGRADE_FAILED", "MANAGER_MISMATCH", "SYNC_FAILED"])
def test_failed_upgrade_does_not_sync(command, tmp_path, monkeypatch, failure):
    command("setup", "--runtime", "codex")
    (tmp_path / ".codex/hooks.json").unlink()
    monkeypatch.setattr(update, "manager", lambda: "uv")
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "fixctl"))
    before = files(tmp_path)

    def run(cwd, *args, **kwargs):
        if args == ("uv", "tool", "dir"):
            return str(tmp_path / "other" if failure == "MANAGER_MISMATCH" else tmp_path)
        assert failure != "MANAGER_MISMATCH"
        if failure == "UPGRADE_FAILED" or args[0] == sys.executable:
            raise ValueError("tool failed")
        return ""

    monkeypatch.setattr(update, "run", run)
    assert command("update", ok=False)["code"] == failure
    assert files(tmp_path) == before


def test_bad_optional_package_does_not_block_setup(tmp_path, command):
    package = tmp_path / "packages/web"
    package.mkdir(parents=True)
    (package / "package.json").write_text("{")
    result = command("setup")["diagnostics"]
    assert "CHECK_PACKAGE_MANIFEST" in result["warnings"]
    assert result["packages"][1]["path"] == "packages/web"
    assert "fixctl.reviewer" in result["review"]["next_action"]


def test_setup_rejects_linked_destination_before_writing(tmp_path, command):
    folder = tmp_path / ".claude"
    folder.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (folder / "skills").symlink_to(outside, target_is_directory=True)
    command("setup", "--runtime", "claude", ok=False)
    assert not (tmp_path / ".fixctl.toml").exists()
    assert not list(outside.iterdir())
