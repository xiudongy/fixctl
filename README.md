# `fixctl`

> **A deterministic, language-agnostic production bugfix control plane for coding agents.**

Coding agents are great at reasoning and writing patches — and terrible at policing themselves under production stakes. `fixctl` separates **judgment** (the AI agent) from **governance** (a deterministic Python control plane):

- **State machine & auto-escalating risk tiers (`T0`–`T3`)**: Agents cannot skip steps, move goalposts, or self-declare completion.
- **Same-script `base` (RED) vs `fix` (GREEN) evidence**: Acceptance criteria (`ac.json`) freeze after reproduction.
- **Language-agnostic core**: Works out of the box on **TypeScript/JS**, **Python**, **Java**, **Go**, and **Monorepos** via unified JUnit XML / Go `-json` / `ac.jsonl` parsing, 3-ring `rg` related-test discovery, and declarative diff risk patterns.
- **Two-tier local verification**: Zero-config `worktree` mode by default + opt-in `ephemeral` container/compose lifecycle hooks with guaranteed `down -v` teardown.
- **Blind independent review + Cryptographic Agent Seals**: `PreToolUse` / `SubagentStop` / `Stop` hooks prevent force-pushing, PR merging, human-command spoofing, and review tampering.
- **Honest verdicts & incremental `revise`**: Labels (`Fixed`, `Partly fixed`, `Unit verified`, `Not proven`) come strictly from gate records; post-publish PR feedback routes through `lite / unit / proof / full` delta tracks reusing verified `base` proof.
- **Cross-runtime & extensible**: Native setup for **Claude Code**, **Codex**, and **Antigravity**; GitHub Issues/PR built in with clean adapter protocols for **Linear**, **Jira**, and **GitLab**.

---

## Quick Start (2 Minutes)

```bash
# 1. Install (Python 3.12+, zero third-party runtime dependencies)
uv tool install .

# 2. Auto-detect your single-repo or monorepo stack & write .fixctl.toml
fixctl init

# 3. Install bundled Skill + Guardrail Hooks for your agent runtime
fixctl setup claude        # or: fixctl setup codex | fixctl setup antigravity

# 4. Verify environment readiness
fixctl doctor

# 5. Start a governed bugfix from a GitHub Issue (or local ticket)
fixctl intake https://github.com/org/repo/issues/418
fixctl next GH-418
```

## Documentation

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
