"""Skill contract tests: guarantee bundled skill docs never drift from live CLI commands and state machine steps."""

from __future__ import annotations

import re

from fixctl.adapters.runtime import bundled_skill_dir
from fixctl.cli import build_parser
from fixctl.core.models import Step


def _cli_subcommands() -> set[str]:
    parser = build_parser()
    for action in parser._actions:
        if hasattr(action, "choices") and isinstance(action.choices, dict):
            return set(action.choices.keys())
    return set()


def test_every_step_has_bundled_step_doc() -> None:
    skill_dir = bundled_skill_dir()
    assert (skill_dir / "SKILL.md").is_file()
    assert (skill_dir / "rules.md").is_file()
    for step in Step:
        step_doc = skill_dir / "steps" / f"{step.value}.md"
        assert step_doc.is_file(), f"Missing bundled step doc: {step_doc}"


def test_every_cli_command_cited_in_skill_exists() -> None:
    valid_cmds = _cli_subcommands()
    skill_dir = bundled_skill_dir()
    cmd_re = re.compile(r"\bfixctl[ \t]+([a-z][a-z0-9_-]*)\b")
    for md in sorted(skill_dir.rglob("*.md")):
        text = md.read_text(encoding="utf-8")
        for m in cmd_re.finditer(text):
            sub = m.group(1)
            # Ignore prose phrases like "fixctl control-plane"
            if sub in ("control", "agents", "hooks", "skill", "owns", "enforces", "worktree", "issues"):
                continue
            assert sub in valid_cmds, f"{md.name} references unknown subcommand `fixctl {sub}`"
