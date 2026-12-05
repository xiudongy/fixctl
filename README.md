# `fixctl`

> **A deterministic, language-agnostic production bugfix control plane + Skill Pack for coding agents.**

Coding agents are great at reasoning and writing patches — and terrible at policing themselves under production stakes. `fixctl` separates **judgment** (the AI agent via the `/fixctl` Skill) from **governance** (a deterministic Python control plane CLI + runtime hooks):

- **Skill-first UX (`/fixctl`)**: Developers don't hand-type control-plane commands. Type `/fixctl https://github.com/org/repo/issues/418` (or describe the bug in chat) inside **Claude Code**, **Codex**, or **Antigravity** — the bundled Skill orchestrates isolated subagents and composes all `fixctl` CLI gates behind the scenes.
- **State machine & auto-escalating risk tiers (`T0`–`T3`)**: Agents cannot skip steps, move goalposts, or self-declare completion.
- **Same-script `base` (RED) vs `fix` (GREEN) evidence**: Acceptance criteria (`ac.json`) freeze after reproduction.
- **Language-agnostic core**: Works out of the box on **TypeScript/JS**, **Python**, **Java**, **Go**, and **Monorepos** via unified JUnit XML / Go `-json` / `ac.jsonl` parsing, 3-ring `rg` related-test discovery, and declarative diff risk patterns.
- **Two-tier local verification**: Zero-config `worktree` mode by default + opt-in `ephemeral` container/compose lifecycle hooks with guaranteed `down -v` teardown.
- **Blind independent review + Cryptographic Agent Seals**: `PreToolUse` / `SubagentStop` / `Stop` hooks prevent force-pushing, PR merging, human-command spoofing, and review tampering.
- **Honest verdicts & incremental `revise`**: Labels (`Fixed`, `Partly fixed`, `Unit verified`, `Not proven`) come strictly from gate records; post-publish PR feedback routes through `lite / unit / proof / full` delta tracks reusing verified `base` proof.
- **Cross-runtime & extensible**: Native `/fixctl` Skill + Slash Command + Hook setup for **Claude Code**, **Codex**, and **Antigravity**; GitHub Issues/PR built in with clean adapter protocols for **Linear**, **Jira**, and **GitLab**.

---

## Quick Start (2 Minutes)

### 1. One-Time Repo Setup (Terminal)

```bash
# Install CLI + bundled Skill Pack (Python 3.12+, zero third-party runtime dependencies)
uv tool install git+https://github.com/xiudongy/fixctl.git

# Auto-detect your single-repo or monorepo stack & write .fixctl.toml
fixctl init

# Install `/fixctl` Skill, slash entrypoint, subagents, and guardrail hooks
fixctl setup claude        # or: fixctl setup codex | fixctl setup antigravity

# Verify environment readiness
fixctl doctor
```

### 2. Daily Bugfix (Inside Claude Code / Codex / Antigravity)

You don't type `fixctl intake / next / done` manually — invoke the Skill via **`/`** (or natural language), and the Skill composes every `fixctl` CLI gate and isolated subagent automatically:

```text
# Start a governed production bugfix directly from chat:
/fixctl https://github.com/org/repo/issues/418

# Handle PR review / CI / QA feedback incrementally (reuses base proof):
/fixctl revise GH-418 Handle empty cart list

# Or just ask in natural language:
"Use fixctl to fix GitHub issue #418"
```

> **Human-only governance overrides**: Only red-line decisions (`fixctl waive`, `fixctl accept`, `fixctl decide`) are reserved for humans — either from your own shell or by replying `/fixctl accept ...` / `/fixctl decide ...` / `/fixctl revise ...` on the GitHub PR.

## Documentation

- [**User Guide (8 Production Scenarios & FAQ)**](docs/USER-GUIDE.md)
- [MVP Specification](docs/MVP-SPEC.md)
- [Technical Design Document](docs/TECH-DESIGN.md)
- [Bundled Universal Skill](fixctl/skill/SKILL.md)

## Development

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv build --wheel
```
