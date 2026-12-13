<div align="center">

# `fixctl`

**Let AI fix production bugs — without trusting AI to police itself.**

*A deterministic, language-agnostic bugfix control plane + Skill Pack for coding agents.*

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB.svg)](https://www.python.org/)
[![Zero Runtime Dependencies](https://img.shields.io/badge/dependencies-0%20stdlib%20only-2ea44f.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Runtimes](https://img.shields.io/badge/agents-Claude%20Code%20%7C%20Codex%20%7C%20Antigravity-7c3aed.svg)](#-2-minute-quick-start)

[**English**](README.md) · [**简体中文**](README.zh-CN.md) · [**Production Playbook (EN)**](docs/USER-GUIDE.en.md) · [**实战场景指南 (中文)**](docs/USER-GUIDE.md)

</div>

## Adaptive delivery pilot

Keep your existing Issue command. The default stays `standard`. With `profile = "adaptive"`, set verifier cost to `fast` or `expensive` to pilot independent review of actual proof. Risk determines review depth and cost determines order. See [configuration, timing, usage and rollback](docs/ADAPTIVE-DELIVERY.md).



---

## Why `fixctl`?

Coding agents are phenomenal at reading code, tracing root causes, and writing patches.
**They are terrible at policing themselves under production stakes.**

Left ungoverned, a coding agent fixing a production bug will happily weaken a failing test so it turns green, declare *"Fixed!"* without running the reproduction against `main`, rationalize away its own review findings, sneak risky billing/auth edits into a "minor PR tweak," leak `.env` credentials into a PR body, or burn hours looping on a stale branch.

**`fixctl` makes it safe to let AI fix bugs on production systems.** It separates **judgment** (the AI agent via the `/fixctl` Skill) from **governance** (a deterministic Python control plane + runtime hooks) and **accountability** (the human engineer):

| Pillar | What `fixctl` Guarantees in Production |
| --- | --- |
| **Controllable** | Strict 8-step state machine, auto-escalating risk tiers (`T0`–`T3`), hard retry budgets, typed `STOP` gates, isolated `git worktree` execution, and 4-track incremental `revise` with non-bypassable Hard Floors. |
| **Auditable** | Every step writes structured, Git-verified artifacts (`ac.json`, `diagnosis.json`, `risk.json`, `related.json`, `test-quality.json`, `review-*.json`, `verify.json`, `scorecard.json`) into `.fixctl/tickets/<ID>/`. |
| **Trustworthy** | Blind independent reviewers (`attack` + `tests`) that never read the fixer's rationalization, deterministic test quality & hunk-level mutation auditing (`verify-tests`), pre-publish `STALE_BASE` drift guard, and zero-false-positive secret scanning. |
| **Tamper-Proof** | SHA-256 frozen acceptance criteria & repro scripts, same-script `base` (RED) vs `fix` (GREEN) proof, cryptographic **Agent Seals** on review files & fixer commits, `PreToolUse` AST shell guardrails, and code-computed verdict labels. |
| **Clear Human–AI Authority** | AI investigates, patches, and proves in an isolated worktree. Humans exclusively hold red-line authority: `waive`, `accept`, `decide`, `architecture_choice`, and PR merge. Agents literally cannot invoke them. |
| **Delivery efficiency** | Zero-friction `/fixctl #418` chat UX, zero interruption to your working tree, parallel blind reviews, deterministic 2-hop & Smart Delta Context Packs, base-proof reuse on `revise`, role-aware model routing, and compounding `.fixctl/checklists/`. |

---

## Naked AI Agent vs. `fixctl`-Governed Agent

| Production Failure Mode | Naked Coding Agent | With `fixctl` Control Plane |
| --- | --- | --- |
| **Moving goalposts** | Silently loosens assertions or deletes a failing test case to "pass." | `ac.json` & `repro/` are **SHA-256 frozen** after reproduction; any edit fails the gate. |
| **"Trust me, it's fixed"** | Claims victory from code inspection or a one-sided test run. | Runs the **exact same frozen script** on detached `base` (**RED**) and `fix` (**GREEN**). |
| **Fake / tautological tests** | Writes tests that pass even before the bug is fixed, hang forever, or leak globals. | `fixctl verify-tests` enforces **base fast-fail**, deadlock timeouts, JS `globalThis`/rejection guards, and **hunk-level mutation testing**. |
| **Self-review bias** | Same context window writes the fix and approves its own PR. | Spawns **isolated blind reviewers** (`attack` + `tests`) who never see fixer prose or `facts.md`, sealed via `SubagentStop` SHA-256 hashes. |
| **Risky diff creep** | "One-line fix" quietly mutates auth, billing, SQL, or DB migrations. | `fixctl risk` scans diff lines & paths and **auto-escalates `T1 → T2 → T3`** objectively. |
| **Sneaky PR review rework** | "Small review fix" breaks unrelated packages or skips re-verification. | `fixctl revise` enforces 4 tracks (`lite`/`unit`/`proof`/`full`) with **Hard/Soft Floors** while reusing verified `base` proof. |
| **Dirty workspace / bad Git ops** | Edits your uncommitted checkout, runs `git add .`, `--no-verify`, or force-pushes. | Isolates every ticket in `.fixctl/worktrees/<ID>`; `PreToolUse` hook blocks `git add .`, `--force`, `--no-verify`, direct push to `main`, and `gh pr merge`. |
| **Hallucinated root causes** | Cites nonexistent files or wrong line numbers. | `gate_diagnose` & `gate_scope` run `git show` to verify every `file:line@sha` citation against locked `base`. |
| **Leaking secrets in PRs** | Pastes `.env` tokens or DSNs from debug logs into GitHub PR descriptions. | `fixctl render` scans exact `.env` secret values + known token regexes; blocks publish with exit code `3`. |
| **Blurred accountability** | Unclear what AI decided vs. what a human actually approved. | Only verified human accounts can `waive` / `accept` / `decide` (bound to `head_sha` & finding ID); PRs open as **Draft** for human merge. |

---

## How It Works: The 8-Step Deterministic Control Plane

```mermaid
flowchart LR
    U["Human: /fixctl #418"] --> S1["1. intake<br/>Lock base SHA + isolated worktree"]
    S1 --> S2["2. repro<br/>Prove Base RED + SHA-256 Freeze ACs"]
    S2 --> S3["3. diagnose<br/>Git-verified file:line@sha + L0 Check"]
    S3 -->|"Architectural<br/>elimination?"| STOP_A["STOP: architecture_choice<br/>Human picks Option A or B"]
    STOP_A --> S4
    S3 --> S4["4. scope<br/>Sibling scan + blind plan review"]
    S4 --> S5["5. fix<br/>2-hop pack + patch + risk + related + verify-tests"]
    S5 --> S6["6. review<br/>Parallel blind attack & tests + Seals"]
    S6 -->|"High/Critical finding"| S5
    S6 --> S7["7. verify<br/>Same script: Base RED -> Fix GREEN"]
    S7 --> S8["8. publish<br/>Drift guard + privacy scan + Honest Draft PR"]
    S8 -->|"PR review / CI / QA"| REV["4-Track Incremental revise<br/>lite / unit / proof / full"]
    REV --> S5
    S8 --> H["harvest --promote-checklists<br/>Compounding .fixctl/checklists/"]
```

> **T0 Non-Code Fast Track**: If reproduction/investigation proves the report is `by_design`, `config_or_data`, `fixed_on_main`, `duplicate`, or `wontfix`, `fixctl classify <TICKET> --t0 <verdict>` switches cleanly to the `T0` pipeline — an independent reviewer still blind-audits the non-code evidence (preventing lazy AI dismissal), then posts a structured comment to the issue without opening a junk PR.

---

## Anti-Fraud & Trust Architecture

`fixctl` assumes coding agents can accidentally (or creatively) take shortcuts when stuck. Every invariant is enforced in deterministic Python code — **never by prompt politeness alone**:

| If an AI Agent Tries To… | Deterministic Control-Plane Defense |
| --- | --- |
| **Edit `state.json` directly** to fake a passed gate | `PreToolUse` hook blocks both Write/Edit tools and shell/Python/sed redirections touching `state.json`. Only `fixctl` writes state atomically via `fcntl.flock` + `os.replace`. |
| **Edit `ac.json` or `repro/run.sh`** after reproduction | `gate_repro` computes canonical SHA-256 digests (`ac_digest`, `defect_digest`, `scripts_digest`). Every downstream gate (`scope`, `fix`, `verify`) re-verifies them. |
| **Alter or forge `review-*.json`** to erase findings | `PreToolUse` blocks non-reviewer edits; `SubagentStop` hashes the reviewer's file into `state.seals.files`. Any post-exit byte change fails `gate_review`. |
| **Commit code from the orchestrator** instead of `fixer` | `SubagentStop` records the Git HEAD left by `fixctl-fixer` in `state.seals.heads`. Unsealed commits fail `gate_fix`. |
| **Disable seals via `FIXCTL_AGENT_SEALS=0`** | `PreToolUse` blocks inline/exported `FIXCTL_AGENT_SEALS=` overrides; in `profile = "strict"`, seals are non-bypassable even by env vars. |
| **Write tautological or flaky tests** | `fixctl verify-tests` runs changed tests on a detached `base` worktree (catching `TAUTOLOGY_ON_BASE` and `DEADLOCK_ON_BASE`), injects a Node `globalThis`/`unhandledRejection` leak guard, and reverse-applies each production diff hunk (`SURVIVED_MUTANT`). |
| **Bypass Git hooks or merge its own PR** | `PreToolUse` recursively parses shell pipelines, `sh -c`, `eval`, `uv run`, `xargs`, and heredocs — refusing `--no-verify`, `-c core.hooksPath`, `git add -A/.`, `git push --force`, pushes to `main`/`master`, `gh pr merge`, and `gh api .../pulls/*/merge`. |
| **Run `fixctl waive` / `accept` / `decide`** | `PreToolUse` blocks `fixctl waive|accept|decide|hook` (including `python -m fixctl ...`). GitHub comment ingestion verifies `user.type == "User"`, rejects bots & `agent_accounts`, checks `allowed_associations` (`OWNER`/`MEMBER`/`COLLABORATOR`), and ignores fenced code blocks & blockquotes. |
| **Abandon an active ticket mid-flight** | `Stop` hook blocks orchestrator exit if a claimed ticket has neither completed nor recorded a typed `fixctl stop --reason ...`. |
| **Publish on top of conflicting `main` commits** | Pre-fix `base_drift` auto-syncs cited lines (`±10` lines); pre-publish `drift` guard stops with `STALE_BASE` if `origin/<default_branch>` modified overlapping files. |

---

## Human–AI Authority Matrix

No ambiguity about who owns what in production:

| Responsibility | AI Agent (`/fixctl` Skill) | `fixctl` Control Plane | Human Engineer |
| --- | :---: | :---: | :---: |
| Reproduce bug, diagnose root cause, scan siblings, write fix & tests | **Owns** *(in isolated worktree)* | Verifies citations, freezes ACs, runs gates | — |
| Classify risk tier (`T0`–`T3`), run `base` vs `fix` proof, audit test quality | Executes when instructed | **Owns** *(deterministic, non-negotiable)* | Configures `.fixctl.toml` |
| Blind code & plan review (`attack`, `tests`, `plan`, `conclusion`) | **Isolated reviewer subagent** | Enforces blindness & SHA-256 Agent Seals | — |
| Compute final honesty verdict (`Fixed`, `Partly fixed`, `Not proven`, …) | Never touches | **Owns** *(pure function of gate records)* | Audits in PR body |
| Choose between local patch vs. architectural elimination (`ARCHITECTURE_CHOICE`) | Surfaces evidence-backed options | Enforces `STOP` before coding | **Exclusive Owner** |
| Waive High/Critical review finding (`waive`), accept `NV`/`OP` gap (`accept`), decide unproven AC (`decide`) | **Blocked by hook** | Enforces human identity & `head_sha` binding | **Exclusive Owner** |
| Approve & merge Pull Request into `main` | **Blocked by hook** | Opens Draft PR only | **Exclusive Owner** |

---

## What You Actually Get: A Deterministic, Auditable Draft PR

Every PR description is rendered deterministically by `fixctl render` from verified JSON gate artifacts (after passing the privacy secret scan) — never hand-waved by an LLM:

```markdown
## GH-418: Coupon exceeding subtotal produces negative checkout total

**Verdict:** `Fixed` · **Verification Tier:** `T2` · **Head:** `d4e89b1c2a`

### Root Cause
- **First wrong decision:** `src/billing/pricing.ts:42@a9f31c2e80` — `applyCoupon()` subtracted fixed discount without clamping floor at `0`.
- **Evidence:** `AC-1` reproduced `applyCoupon(1000, 1500) === -500` on locked base `a9f31c2e80`.

### Verification Evidence (`base` vs `fix`)

| AC | Kind | Level | Base | Fix | Result |
| --- | --- | --- | --- | --- | --- |
| `AC-1` | defect | unit | `fail` | `pass` | **PASS** |
| `AC-2` | guard | unit | `pass` | `pass` | **PASS** |

### Gate Criteria
- [x] `c1_same_repro_base_and_fix`
- [x] `c2_every_ac_expected`
- [x] `c3_related_tests_green`
- [x] `c4_ci_green`
- [x] `c5_review_settled`

### Diff & Regression Scope
- Production diff: **2** file(s), **+14 / -4** lines
- Affected packages: `services-billing`
- Risk triggers: `money_billing`
- Related regression check: `PASS`

---
*Generated deterministically by `fixctl` from verified gate records.*
```

---

## 2-Minute Quick Start

### Step 1: One-Time Repository Setup (Terminal)

```bash
# 1. Install CLI + bundled Skill Pack (Python 3.12+, zero third-party runtime dependencies)
uv tool install git+https://github.com/xiudongy/fixctl.git

# 2. Auto-detect single-repo / monorepo stack & write .fixctl.toml (+ .gitignore .fixctl/)
fixctl init

# 3. Install /fixctl Skill, slash entrypoint, 6 subagent roles & guardrail hooks
fixctl setup claude        # or: fixctl setup codex | fixctl setup antigravity
                           # add --scope user for personal cross-repo setup

# 4. Verify environment & guardrail readiness
fixctl doctor
```

### Step 2: Daily Bugfixing (Inside Your AI Coding Agent)

Developers **never hand-type control-plane CLI steps**. Invoke `/fixctl` — or just speak naturally — inside **Claude Code**, **Codex**, or **Antigravity**:

```text
# End-to-end governed production bugfix:
/fixctl https://github.com/org/repo/issues/418

# Incremental rework from PR review / CI / QA feedback (reuses verified base proof):
/fixctl revise GH-418 Handle empty cart list and negative tax rate

# Resume after a human replies with /fixctl accept|decide|revise on GitHub:
/fixctl resume GH-418 https://github.com/org/repo/pull/419#issuecomment-123456789

# Or just use natural language:
"Use fixctl to fix GitHub issue #418 and open a Draft PR once blind review and base-vs-fix proof pass."
```

| Runtime | Setup Command | Installed Entrypoints | Invoke In Chat |
| --- | --- | --- | --- |
| **Claude Code** | `fixctl setup claude` | `.claude/skills/fixctl/`, `.claude/commands/fixctl.md`, 6 `.claude/agents/fixctl-*.md`, `.claude/settings.json` hooks | `/fixctl #418` |
| **OpenAI Codex** | `fixctl setup codex` | `.codex/skills/fixctl/`, `.codex/prompts/fixctl.md`, `.codex/hooks.json` | `/prompts:fixctl #418` / `$fixctl` |
| **Antigravity (AGY)** | `fixctl setup antigravity` | `.agents/skills/fixctl/`, `.agents/workflows/fixctl.md`, `.agents/hooks.json` | `/fixctl #418` |

---

## Measuring delivery efficiency

Governance shouldn't slow teams down — `fixctl` eliminates the token waste, context thrash, and merge-conflict pain of ungoverned AI runs:

- **Zero Working-Tree Interruption**: Every ticket runs inside `.fixctl/worktrees/<TICKET>` (with optional `worktree_setup_cmd` for `pnpm install` / `uv sync`). Keep working on your own branch while AI fixes bugs in parallel.
- **Parallel Blind Reviews**: When `parallel_reviews = true` (default), `fixctl next` dispatches `R1-attack` and `R1-tests` concurrently in a single turn.
- **Deterministic 2-Hop Context Packs & Smart Delta Packs (`fixctl pack`)**: Automatically extracts modified functions & shared state keys, builds a 2-hop caller/state reference map, and switches to compact `delta` (or `expanded_delta` when new files/state keys appear) on rework rounds — slashing reviewer token usage while keeping blind reviewers strictly isolated (`--blind`).
- **4-Track Incremental `revise` with Base-Proof Reuse**: Post-PR review/CI/QA feedback routes cleanly to `lite` (tests only), `unit` (local safe refactor), `proof` (reuses verified `base` proof, re-runs only `fix`), or `full` (Hard Floor on DB migrations, new monorepo packages, or broken Guard ACs).
- **Role-Aware Model & Effort Routing (`[models]`)**: Route `diagnoser`, `fixer`, and full `reviewer` to high-effort models, `delta_reviewer` to medium, and `harvester` to low.
- **Compounding Engineering Memory (`harvest --promote-checklists`)**: High-signal blind review findings automatically distill into compact `<= 15`-line domain checklists under `.fixctl/checklists/*.md` (matched by file globs) and get injected into future Fixer context packs so your codebase never repeats the same bug class twice.
- **Instant Startup, Zero Dependency Bloat**: Pure Python 3.12+ standard library core (`dependencies = []`, `< 40ms` CLI startup).

---

## Honest Verdicts & Objective Risk Tiers

### Honest Epistemic Verdict Labels (Computed Strictly by Code)

| Code-Fix Verdict | Exact Meaning |
| --- | --- |
| **`Fixed`** | All active defect ACs measured `base=fail → fix=pass`, all guard ACs `pass → pass`, related tests green, blind review settled, CI green. |
| **`Fixed under injected condition`** | Same as `Fixed`, except reproduction relied on an explicitly declared injected fault/condition (requires human acceptance). |
| **`Unit verified (UI/API not exercised)`** | Defect AC declared `ui`/`api` level, but verification only measured `unit` level. |
| **`Partly fixed`** | Core proof ran, but a gate was waived, an AC is `unproven`, a guard failed, or CI is still `pending`. |
| **`Not proven`** | Same-script `base` vs `fix` proof was not completed or did not satisfy defect ACs. **Do not merge.** |

*(Non-code `T0` verdicts: `Not a defect: works as designed` · `Not a code defect: configuration or data` · `Already fixed on main` · `Duplicate of an existing issue` · `Won't fix`.)*

### Automatic Risk Tier Escalation (`T0`–`T3`)

| Tier | Triggered Automatically When… |
| --- | --- |
| **`T0`** | Verified non-code conclusion (`by_design`, `config_or_data`, `fixed_on_main`, `duplicate`, `wontfix`). |
| **`T1`** | Small, local patch (`<= 2` prod files, `<= 50` changed prod lines, 0 risk triggers, 1 package). |
| **`T2`** | Prod diff exceeds size threshold; OR matches built-in/custom risk patterns (`auth_permission`, `money_billing`, `destructive_delete`, `concurrency_lock`, `sql_query_mutation`, `external_network`, `time_timezone`, `state_transition`); OR touches API/schema contracts (`openapi*`, `*.proto`, `*.graphql`, `schema/`); OR fixes sibling sites. |
| **`T3`** | Modifies DB migrations (`migrations/`, `alembic/`, `flyway/`, `liquibase/`, `prisma/migrations/`, `*.sql`); OR spans `>= 2` monorepo packages; OR relies on an `injected` defect AC. |

---

## Language, Stack & Verifier Support

- **Out-of-the-Box Presets (`fixctl init`)**: **TypeScript / JavaScript** (`vitest`, `jest`, `pnpm`/`yarn`/`npm`), **Python** (`pytest`, `uv`), **Go** (`go test -json`), **Java** (`maven` / `gradle` Surefire JUnit XML), **Monorepos** (`pnpm-workspace.yaml`, `package.json workspaces`, `go.work`, `apps/*`, `packages/*`, `services/*`), plus custom commands for Rust, Ruby, C#, PHP, etc.
- **Two-Tier Verification (`[verifier]`)**:
  - `mode = "worktree"` *(default, zero-config)*: Detached `base` worktree vs. ticket `fix` worktree with automatic overlay of newly added tests.
  - `mode = "ephemeral"`: Container / Docker Compose lifecycle (`up` → `health` polling → frozen checks → **guaranteed `try/finally` `down -v` teardown**) with isolated `{run_id}` and dynamic `{port}`.
- **Trackers & Forges**: **GitHub Issues / PRs / Actions** built in via `gh`; **Local / Air-Gapped** mode built in (`--offline` / `provider = "local"`); clean hexagonal adapter protocols (`TrackerAdapter`, `ForgeAdapter`, `ChannelAdapter`) for **Linear**, **Jira**, and **GitLab**.

---

## Documentation Hub

| Document | Best For |
| --- | --- |
| [**Production Playbook & 12 Real-World Scenarios (English)**](docs/USER-GUIDE.en.md) | Day-0 rollout, all 12 production scenarios, `.fixctl.toml` cookbook, PR command cheat sheet, and incident runbook. |
| [**实战场景用户指南（中文完整版）**](docs/USER-GUIDE.md) | 中文团队落地指南、12 大真实生产场景、配置大全、红线指令速查与排错手册。 |
| [**中文 README**](README.zh-CN.md) | 中文项目总览与核心理念。 |
| [**Technical Design Document**](docs/TECH-DESIGN.md) | Hexagonal architecture, JSON schemas, adapter protocols, and security internals. |
| [**MVP Specification**](docs/MVP-SPEC.md) | Design invariants, tier specifications, and governance profiles. |
| [**Bundled Universal Skill**](fixctl/skill/SKILL.md) | Exact orchestration loop and rules executed by coding agents. |

---

## Development

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv build --wheel
```
