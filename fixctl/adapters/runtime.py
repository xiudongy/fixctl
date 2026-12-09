"""Runtime installer (`fixctl setup claude|codex|antigravity`) for bundled skill, subagent roles, & guardrail hooks."""

from __future__ import annotations

import json
import shutil
from importlib import resources
from pathlib import Path
from typing import Any

CLAUDE_AGENT_ROLES: dict[str, dict[str, str]] = {
    "fixctl-reproducer": {
        "role_file": "reproducer.md",
        "description": "Reproduce a defect objectively on locked base and author frozen ac.json checks.",
        "tools": "Read, Grep, Glob, Write, Bash",
    },
    "fixctl-diagnoser": {
        "role_file": "diagnoser.md",
        "description": "Trace evidence-backed root cause on locked base with verified file:line@sha citations.",
        "tools": "Read, Grep, Glob, Write, Bash",
    },
    "fixctl-scanner": {
        "role_file": "scanner.md",
        "description": "Scan repository for sibling defect sites and draft scope.json fix plan.",
        "tools": "Read, Grep, Glob, Write, Bash",
    },
    "fixctl-builder": {
        "role_file": "builder.md",
        "description": "Warm 3-role Builder executing diagnose -> scope -> direct fix (or pausing on P1-plan / shards) after independent repro.",
        "tools": "Read, Grep, Glob, Edit, Write, Bash",
    },
    "fixctl-fixer": {
        "role_file": "fixer.md",
        "description": "Implement the minimal root-cause fix and regression tests inside the isolated ticket worktree.",
        "tools": "Read, Grep, Glob, Edit, Write, Bash",
    },
    "fixctl-reviewer": {
        "role_file": "reviewer.md",
        "description": "Independent adversarial blind reviewer (attack, tests, plan, conclusion). Never reads fixer prose.",
        "tools": "Read, Grep, Glob, Write, Bash",
    },
    "fixctl-harvester": {
        "role_file": "harvester.md",
        "description": "Collect reusable facts, shapes, and gaps into harvest.json at ticket close.",
        "tools": "Read, Grep, Glob, Write, Bash",
    },
}


def bundled_skill_dir() -> Path:
    ref = resources.files("fixctl").joinpath("skill")
    with resources.as_file(ref) as path:
        return path


def _copy_skill_tree(dest: Path) -> Path:
    ref = resources.files("fixctl").joinpath("skill")
    with resources.as_file(ref) as src:
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(src, dest)
    return dest


def _install_claude_agents(agents_dir: Path) -> list[str]:
    """Install named Claude Code subagent definitions so `SubagentStop` records seals with exact role names."""
    agents_dir.mkdir(parents=True, exist_ok=True)
    ref = resources.files("fixctl").joinpath("skill", "roles")
    installed: list[str] = []
    with resources.as_file(ref) as roles_src:
        for agent_name, meta in CLAUDE_AGENT_ROLES.items():
            body = (roles_src / meta["role_file"]).read_text(encoding="utf-8")
            content = (
                "---\n"
                f"name: {agent_name}\n"
                f"description: {meta['description']}\n"
                f"tools: {meta['tools']}\n"
                "---\n\n"
                f"{body}"
            )
            out = agents_dir / f"{agent_name}.md"
            out.write_text(content, encoding="utf-8")
            installed.append(str(out))
    return installed


def _load_json_strict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except ValueError as exc:
        raise ValueError(
            f"Existing config file {path} contains invalid JSON; fix it before running `fixctl setup` "
            f"(refusing to overwrite): {exc}"
        ) from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"Existing config file {path} must be a JSON object")
    return loaded


def _merge_hooks_config(settings_path: Path, *, matcher: str, include_env: bool = True) -> Path:
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    data = _load_json_strict(settings_path)

    if include_env:
        env = data.setdefault("env", {})
        if isinstance(env, dict):
            env["FIXCTL_AGENT_SEALS"] = "1"

    hooks = data.setdefault("hooks", {})
    if isinstance(hooks, dict):
        fixctl_hook = {"type": "command", "command": "fixctl hook"}

        def ensure_event(name: str, ev_matcher: str | None = None) -> None:
            entries = hooks.setdefault(name, [])
            if not isinstance(entries, list):
                entries = []
                hooks[name] = entries
            already = any(
                isinstance(e, dict)
                and any(isinstance(h, dict) and h.get("command") == "fixctl hook" for h in e.get("hooks", []))
                for e in entries
            )
            if not already:
                entry: dict[str, Any] = {"hooks": [fixctl_hook]}
                if ev_matcher:
                    entry["matcher"] = ev_matcher
                entries.append(entry)

        ensure_event("PreToolUse", matcher)
        ensure_event("SubagentStop")
        ensure_event("Stop")

    settings_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return settings_path


def _merge_agy_hooks_config(hooks_path: Path, *, matcher: str) -> Path:
    """Write Antigravity's named-hook `hooks.json` schema (`{"fixctl": {"PreToolUse": [...], "Stop": [...]}}`)."""
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    data = _load_json_strict(hooks_path)
    data["fixctl"] = {
        "PreToolUse": [
            {
                "matcher": matcher,
                "hooks": [
                    {
                        "type": "command",
                        "command": "fixctl hook",
                        "timeout": 10,
                    }
                ],
            }
        ],
        "Stop": [
            {
                "type": "command",
                "command": "fixctl hook",
                "timeout": 10,
            }
        ],
    }
    hooks_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return hooks_path


def _install_slash_command(dest: Path, *, skill_dir: Path, runtime_name: str) -> Path:
    """Install a `/` slash-command / workflow shim that invokes the installed `fixctl` skill."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    skill_md = skill_dir / "SKILL.md"
    rules_md = skill_dir / "rules.md"
    content = (
        "---\n"
        "description: Run a governed production bugfix or post-PR revise via the fixctl control plane\n"
        'argument-hint: "<issue-url | #123 | TICKET | revise TICKET ...>"\n'
        "---\n\n"
        f"# `/fixctl` ({runtime_name} slash entrypoint)\n\n"
        "Invoke the `fixctl` skill to handle this request end-to-end by composing `fixctl` CLI primitives "
        "and isolated subagent roles. Do not ask the user to run control-plane CLI commands manually.\n\n"
        f"1. Read `{skill_md}` and `{rules_md}`.\n"
        "2. Parse the user arguments below and follow the `fixctl` Skill procedure until `STOP`:\n\n"
        "$ARGUMENTS\n"
    )
    dest.write_text(content, encoding="utf-8")
    return dest


def setup_runtime(runtime: str, repo_root: Path, *, scope: str = "project") -> dict[str, Any]:
    """Install bundled `fixctl` skill, `/` slash entrypoint, subagent roles, and guardrail hooks."""
    rt = runtime.strip().lower()
    if rt not in ("claude", "codex", "antigravity", "agy"):
        raise ValueError(f"Unsupported runtime {runtime!r}; choose claude, codex, or antigravity")

    base = Path.home() if scope == "user" else repo_root.resolve()
    result: dict[str, Any] = {"runtime": rt, "scope": scope}

    if rt == "claude":
        skill_dest = _copy_skill_tree(base / ".claude" / "skills" / "fixctl")
        slash_cmd = _install_slash_command(
            base / ".claude" / "commands" / "fixctl.md",
            skill_dir=skill_dest,
            runtime_name="Claude Code",
        )
        agents = _install_claude_agents(base / ".claude" / "agents")
        settings = _merge_hooks_config(
            base / ".claude" / "settings.json",
            matcher="Bash|Write|Edit|MultiEdit|NotebookEdit",
            include_env=True,
        )
        result["skill_dir"] = str(skill_dest)
        result["slash_command"] = str(slash_cmd)
        result["invoke"] = "/fixctl <issue-url | #123 | revise ...>"
        result["agents"] = agents
        result["settings"] = str(settings)
    elif rt == "codex":
        skill_dest = _copy_skill_tree(base / ".codex" / "skills" / "fixctl")
        slash_cmd = _install_slash_command(
            base / ".codex" / "prompts" / "fixctl.md",
            skill_dir=skill_dest,
            runtime_name="Codex",
        )
        hooks_path = _merge_hooks_config(
            base / ".codex" / "hooks.json",
            matcher="shell|exec|Bash|Write|Edit",
            include_env=True,
        )
        result["skill_dir"] = str(skill_dest)
        result["slash_command"] = str(slash_cmd)
        result["invoke"] = "/prompts:fixctl <issue-url>  (or $fixctl / /fixctl)"
        result["hooks"] = str(hooks_path)
    else:
        # Antigravity / AGY: skills live in ~/.agents/skills or <repo>/.agents/skills
        agy_matcher = (
            "run_command|write_file|edit_file|write_to_file|replace_file_content|multi_replace_file_content"
        )
        if scope == "user":
            skill_dest = _copy_skill_tree(Path.home() / ".agents" / "skills" / "fixctl")
            slash_cmd = _install_slash_command(
                Path.home() / ".gemini" / "antigravity" / "global_workflows" / "fixctl.md",
                skill_dir=skill_dest,
                runtime_name="Antigravity",
            )
            hooks_path = _merge_agy_hooks_config(
                Path.home() / ".gemini" / "config" / "hooks.json",
                matcher=agy_matcher,
            )
        else:
            skill_dest = _copy_skill_tree(repo_root.resolve() / ".agents" / "skills" / "fixctl")
            slash_cmd = _install_slash_command(
                repo_root.resolve() / ".agents" / "workflows" / "fixctl.md",
                skill_dir=skill_dest,
                runtime_name="Antigravity",
            )
            hooks_path = _merge_agy_hooks_config(
                repo_root.resolve() / ".agents" / "hooks.json",
                matcher=agy_matcher,
            )
        result["skill_dir"] = str(skill_dest)
        result["slash_command"] = str(slash_cmd)
        result["invoke"] = "/fixctl <issue-url | #123 | revise ...>"
        result["hooks"] = str(hooks_path)

    return result
