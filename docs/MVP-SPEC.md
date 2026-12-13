# `fixctl` MVP Specification (v1.0)

> **A deterministic, language-agnostic Production Bugfix Control Plane for Coding Agents.**
> Agents do judgment. `fixctl` enforces the state machine, evidence contracts, risk tiering, adversarial gates, and human authority boundaries.

---

## 1. Product Positioning & Scope

### 1.1 Target Positioning
- **Form Factor**: Open-source developer CLI + bundled Runtime-Agnostic Skill Pack (`uv tool install fixctl` / `uvx fixctl`).
- **Repository Topology**: Single-repo & Monorepo first (one Git repository, one or more logical packages/workspaces; multi-repo extension hooks reserved).
- **Language Support**: **Language-agnostic core** with zero-config presets for **TypeScript / JavaScript**, **Python**, **Java**, **Go**, plus arbitrary custom command templates for any language (Rust, Ruby, C#, PHP, etc.).
- **Default Collaboration Stack**: **GitHub Issues + GitHub Pull Requests + GitHub Actions** (`gh` CLI / `GITHUB_TOKEN`), with clean plugin contracts (`TrackerAdapter`, `ForgeAdapter`, `ChannelAdapter`) ready for **Linear**, **Jira**, **GitLab**, and **Slack**.
- **Agent Runtimes**: Native support for **Claude Code**, **OpenAI Codex**, **Antigravity (`external`)**, **OpenCode**, and headless CI workers.

### 1.2 Explicit Non-Goals (MVP)
- Multi-repository coordinated builds / cross-repo library snapshot publishing (reserved for V1).
- Shared stateful single-node staging platform leases or MySQL binlog sweepers (reserved for Level 3 Enterprise Verifier plugin).
- Hosted SaaS dashboard or multi-tenant web UI (CLI + structured JSON/Markdown artifacts + GitHub PR UI only).

---

## 2. Core Design Principles (The 6 Non-Negotiable Invariants)

1. **Deterministic Order**: Only `fixctl` writes `state.json` and decides the next step (`fixctl next`) or passes a gate (`fixctl done`). Agents never skip steps or self-declare completion.
2. **Same-Script Evidence (`base` vs `fix`)**: Acceptance Criteria (`ac.json`) freeze after `repro`. The exact same reproduction & guard checks must produce `RED` (reproducing the defect) on locked `base` and `GREEN` on `fix`.
3. **Objective Risk Escalation**: Verification tier (`T0`–`T3`) is computed automatically from diff size, language-agnostic risk patterns, contract changes, and package impact — independent of issue priority.
4. **Independent Blind Review + Agent Seals**: Reviewers never receive the fixer's rationalization. When hooks are active (`FIXCTL_AGENT_SEALS=1`), `SubagentStop` records cryptographic SHA-256 seals of review files and fixer Git HEADs; any post-hoc tampering fails the gate.
5. **Honest Epistemic Labels & Human Authority**: Final verdict labels (`Fixed`, `Partly fixed`, `Unit verified`, `Fixed under injected condition`, `Not proven`) are computed solely from gate & verifier records — never LLM prose. Only verified humans may `waive`, `decide`, or `accept` gaps.
6. **Zero-Pollution Isolation**: All code changes happen inside dedicated `git worktree` checkouts (never touching the user's primary working tree). Ephemeral verification environments tear down cleanly after each run.

---

## 3. Adaptive delivery

### 3.1 Scheduling

Ordinary T1 gets one independent `combined` review covering code and tests. T2, T3 and escalated reviews split into `attack` and `tests`. A risky plan triggers independent review before edits.

Worktree checks normally run before review. Browser and ephemeral checks run after review. A maintainer can override the cost estimate with `[verifier].cost` (`fast` or `expensive`). Check the selected order with `fixctl doctor --json`. A different order never reduces the required proof level.

The runtime can activate seals via `FIXCTL_AGENT_SEALS=1`. Set `require_seals = true` under `[governance]` to enforce them independently of the environment. Configure a runtime that records seals first.

### 3.2 Ticket Verification Tiers (`T0`–`T3`)

| Tier | Meaning | Required Steps |
| --- | --- | --- |
| **T0** | Non-code conclusion | Duplicate and wontfix require intake and publish. Other conclusions also require repro and conclusion review. |
| **T1** | Local low-risk code fix | Frozen repro, diagnosis, scope, fix, verification, combined review, evidence and publication |
| **T2** | Elevated risk (risk pattern hit, contract/API/schema touch, diff size threshold exceeded, or sibling defect fixed) | Adds caller/related impact checks, mandatory split blind review (`attack` + `tests`) |
| **T3** | High-impact change such as migration or coordinated changes across packages | Plan review, guards, split review and independently reviewed verification |

### 3.3 Auto-Escalation Rules (Language-Agnostic)
Evaluated after `diagnose`, `scope`, and every new `fix` HEAD:
- **→ T2**: Production diff `> 2 files` or `> 50 changed lines`; OR diff matches built-in/custom risk patterns (`auth_permission`, `money_billing`, `destructive_delete`, `concurrency_lock`, `sql_query_mutation`, `external_network`, `regex_recursion`, `time_timezone`, `state_transition`); OR touches contract files (`openapi*`, `*.proto`, `*.graphql`, `schema.*`, `types.*`); OR fixes sibling defects across multiple sites.
- **→ T3**: Touches migration files (`migrations/`, `alembic/`, `flyway/`, `liquibase/`, `prisma/migrations/`, `*.sql` schema); OR coordinates production edits across `≥ 2` monorepo packages; OR any defect AC uses an `injected` condition.

---

## 4. Code delivery

1. **`intake`** (`actor: main`): Validate git repo, fetch base commit (`origin/<default_branch>`), fetch issue metadata via `TrackerAdapter`, create isolated worktree `.fixctl/worktrees/<ticket>`, initialize `state.json` and `preflight.json`.
2. **`repro`** (`actor: reproducer`): Author `ac.json` (Acceptance Criteria) and executable verification script/tests; run against locked `base` via `VerifierBackend`; prove every defect AC fails (`RED`) on `base`; freeze `ac.json` + check digest.
3. The Builder traces the first incorrect decision to `src/billing/pricing.ts:42` on the locked base. It records the citation in `diagnosis.json` and checks for sibling defects in `scope.json`. Billing risk triggers independent plan review.
4. The Builder or assigned Fixer commits the patch and regression tests. The Agent runs `risk`, `related` and `verify-tests` on that commit.
5. With the default worktree, `verify` runs the frozen script on both sides. AC-1 must change from fail to pass. AC-2 must stay green.
6. For this T2 change, independent `attack` and `tests` reviewers inspect the complete diff. The tests reviewer checks the original RED, coverage and logs. Without a matching evidence digest, `next` schedules a fresh evidence review. A new commit needs fresh checks.
7. Publish after verifying current evidence identity, drift and privacy. Record the actual outcome.

### 4.1 Post-Publish Incremental Revision (`fixctl revise`)
When PR Review, CI, or QA requests changes after `publish`, lock `baseline_head` and route only the delta (`baseline_head..head`):

| Track | Condition | Required Gates |
| --- | --- | --- |
| **`lite`** | Test/docs/non-production files only | Delta tests GREEN → CI → incremental publish |
| **`unit`** | Scoped refactor/cleanup (no Hard/Soft floor hit, or human `--no-proof`) | Delta `fix` + `related` → optional delta review → CI → publish |
| **`proof`** | Scoped production behavior change or Soft Floor hit (auth/concurrency/billing) | Delta fix, independent review and verification in scheduled order, evidence review and publication |
| **`full`** | Hard Floor hit (schema/migration, new monorepo package outside baseline, broken guard, or `--escalate`) | Reopens `scope` while preserving cached `base` evidence where inputs did not change |

---

## 5. Local Verification Environments

### Mode 1: `worktree` (Default — Zero Infrastructure)
- Operates exclusively in isolated Git worktrees (one for `fix`, temporary detached worktree for `base` baseline runs).
- Runs configured test/repro commands with JUnit XML and/or `ac.jsonl` capture.
- Requires zero Docker or external services.

### Mode 2: `ephemeral` (Opt-in — Full-Stack / DB / Browser E2E)
- Executes declarative lifecycle hooks (`up`, `health`, `down`) with isolated project namespace (`FIXCTL_RUN_ID`, `FIXCTL_PORT`, `FIXCTL_WORKTREE`).
- Typical backend: `docker compose -p fixctl-{run_id} up -d --wait` and `down -v` in a `finally` block (guaranteed teardown on success, failure, or timeout).
- Supports optional Playwright / Chrome DevTools MCP browser verification scripts emitting structured `ac.jsonl` + screenshots.

---

## 6. `.fixctl.toml` Configuration Contract

```toml
version = 1

[project]
name = "my-service"
default_branch = "main"
ticket_dir = ".fixctl/tickets"       # or ~/.fixctl/tickets

[tracker]
provider = "github"                  # github | local | linear (plugin)
repo = "owner/repo"                  # auto-detected from git remote origin

[forge]
provider = "github"                  # github | local | gitlab (plugin)

[channel]
provider = "github-comments"         # github-comments | cli
human_command_prefix = "/fixctl"
agent_accounts = []                  # bot usernames disallowed from human authority commands

[governance]
# require_seals = true
max_gate_failures = 3
max_review_rounds = 5
max_fix_attempts = 2
size_review_files = 2
size_review_lines = 50

[privacy]
secret_env_files = [".env", ".env.local"]
extra_patterns = []

[verifier]
mode = "worktree"                    # worktree | ephemeral
timeout_seconds = 600
# up = "docker compose -p fixctl-{run_id} up -d --wait"
# health = "curl -sf http://127.0.0.1:{port}/health"
# down = "docker compose -p fixctl-{run_id} down -v"

[[packages]]
name = "root"
path = "."
preset = "auto"                      # auto | typescript | python | java | go | custom
test_cmd = ""                        # auto-filled by preset if omitted
related_cmd = ""                     # optional native related-test command
prod_globs = ["**/*"]
test_globs = ["**/*test*", "**/*spec*", "tests/**", "__tests__/**"]
```

---

## 7. Skill Entrypoint & Control-Plane CLI Surface

Developers invoke the bundled **`/fixctl` Skill** inside Claude Code, Codex, or Antigravity (via `/fixctl <issue-url | #123 | revise ...>` or natural language). The Skill orchestrates subagents and composes the deterministic CLI primitives below behind the scenes; humans only run `init / setup / doctor` once and `waive / accept / decide` for red-line governance overrides.

| Command | Purpose |
| --- | --- |
| `fixctl init [--force]` | Auto-detect repo topology (single/monorepo), language stacks (TS/Python/Java/Go), test/CI setup, and write `.fixctl.toml` |
| `fixctl intake <ticket> [--title ...]` | Initialize ticket workspace, lock `base`, create isolated worktree, fetch issue via `TrackerAdapter`, and **auto-pass** the `intake` gate |
| `fixctl next <ticket>` | Output deterministic `STEP`, `ACTOR`, `TIER`, `STEP FILE`, `RESULT FILE`, `AGENT`, and full `BRIEF` (or `STOP` / `ERROR`) |
| `fixctl done <ticket> <step>` | Execute step gate checks for agent-authored steps (`repro`, `diagnose`, `scope`, `fix`, `review`); idempotent for auto-gated steps (`intake`, `verify`, `publish`) |
| `fixctl status <ticket> [--json]` | Show classification, step progress, active revision, seals, and completion label preview |
| `fixctl verify <ticket> [--side base\|fix\|both]` | Run frozen `ac.json` checks & regression tests on `base` and/or `fix`, recording `verify.json` and **auto-passing** the `verify` gate when `--side both` and prerequisites are met |
| `fixctl risk <ticket>` | Compute diff stats, risk pattern hits, contract/migration flags, and tier escalation inputs (`risk.json`) |
| `fixctl related <ticket> [--fresh]` | Discover and execute related tests (Ring 1 diff → Ring 2 `rg` references → Ring 3 native command) |
| `fixctl scan <ticket> --pattern <regex>` | Run language-agnostic same-defect scan across repo/packages (`scan.json`) |
| `fixctl revise <ticket> --source review\|ci\|qa --summary <text> [--track lite\|unit\|proof\|full]` | Open incremental post-publish revision with objective diff floor enforcement |
| `fixctl stop <ticket> --reason <reason> --detail <text>` | Record typed stop (`product_question`, `blocked`, `not_reproduced`, etc.) |
| `fixctl resume <ticket> [--reply <ref>] [--redo <step>]` | Resume stopped ticket and ingest verified human commands (`/fixctl accept|decide|revise`) |
| `fixctl waive / decide / accept <ticket> ...` | Human-only governance commands (refused by `fixctl hook` inside agent sessions) |
| `fixctl render <ticket>` | Deterministically render PR body, evidence table, and issue summary with privacy secret checks |
| `fixctl publish <ticket> [--dry-run]` | Push branch, create/update Draft PR via `ForgeAdapter`, post evidence comment via `TrackerAdapter`, and **auto-pass** the `publish` gate |
| `fixctl harvest <ticket> \| --all` | Collect reusable `facts`, `shapes`, and `gaps` at ticket close |
| `fixctl scorecard <ticket> \| --all` | Report elapsed time, gate failures, rework loops, and token/cost usage |
| `fixctl setup <claude\|codex\|antigravity>` | Install bundled universal `fixing-bugs` skill, agent roles, and guardrail hooks for the chosen runtime |
| `fixctl doctor` | Validate Git, `gh`, test runners, config schema, hooks, and environment health |
| `fixctl hook` | `PreToolUse` / `SubagentStop` / `Stop` guardrail hook binary (exit 2 blocks forbidden actions) |

---

## 8. Epistemic Verdict Labels (Deterministic)

Computed strictly from gate records (`verify.json`, `related.json`, `ci.json`, `review-*.json`, `scope.json`):
- **T0**: Explicit non-code conclusion (`Not a defect: works as designed`, `Already fixed on main`, `Not a code defect: configuration or data`, `Duplicate`, `Won't fix`).
- **T1–T3**:
  - `Fixed`: All 5 criteria met (`base` RED & `fix` GREEN on same checks, all ACs expected, related/CI green, scope & review settled, zero unaccepted gaps/waivers).
  - `Unit verified`: All unit/integration checks pass, but defect AC requires UI/E2E level not exercised.
  - `Fixed under injected condition`: All checks pass, but a defect AC required an injected precondition.
  - `Partly fixed`: Some criteria met, or human `waive` applied, or an `unproven` AC exists.
  - `Not proven`: Verification incomplete or core defect reproduction unproven.

---

## 9. MVP Success Criteria (Production Readiness Bar)

1. **Zero external runtime dependencies** in core package (Python 3.12+ standard library only; installs cleanly via `uv build --wheel`).
2. **Full quality gates**: `ruff check`, `ruff format --check`, `pyright` (strict/standard) all **0 errors**.
3. **Adversarial contract test suite**: Automated tests proving every invariant (tampered review file rejected by seal, fixer-less commit rejected, agent calling `waive`/`accept`/`decide` blocked by hook, `git push --force` / `gh pr merge` blocked by hook, `ac.json` mutation after freeze rejected, base drift reopens diagnosis/scope, privacy scanner catches known token formats & `.env` values without false positives on commit SHAs, `revise` hard/soft floors cannot be bypassed).
4. **Real multi-stack end-to-end verification**: Automated E2E tests exercising real Git repositories with `worktree` isolation across Python, TypeScript, Go, Java, and Monorepo layouts, plus `ephemeral` lifecycle teardown verification.
5. **Skill Contract Verification**: Automated test guaranteeing every CLI command, flag, stop reason, and tier referenced in `SKILL.md` / `steps/*.md` matches the live CLI & engine.
