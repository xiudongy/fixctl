# `fixctl` Production Playbook (12 Real-World Scenarios)

> **Let AI fix production bugs safely: controllable, auditable, trustworthy, tamper-proof, clear human–AI authority, and measurable delivery time.**
>
> This playbook is the end-to-end operational manual for engineering teams adopting `fixctl` — from a 5-minute solo pilot to regulated core repositories, polyglot monorepos, and full-stack container E2E verification.
>
> **Navigation**: [English Playbook (current)](USER-GUIDE.en.md) · [中文实战指南](USER-GUIDE.md) · [English README](../README.md) · [中文 README](../README.zh-CN.md)



## Adaptive delivery pilot

Keep your existing Issue command. The default stays `standard`. With `profile = "adaptive"`, set verifier cost to `fast` or `expensive` to pilot independent review of actual proof. Risk determines review depth and cost determines order. See [configuration, timing, usage and rollback](ADAPTIVE-DELIVERY.md).

---

## Table of Contents

1. [The Mental Model: Why You Can Finally Trust AI on Production Bugs](#1-the-mental-model-why-you-can-finally-trust-ai-on-production-bugs)
2. [Day-0 Team Rollout Guide (5-Minute Setup & 3-Week Adoption Path)](#2-day-0-team-rollout-guide-5-minute-setup--3-week-adoption-path)
3. [Zero-Memorization Daily UX (Natural Language & `/` Entrypoints)](#3-zero-memorization-daily-ux-natural-language---entrypoints)
4. [12 Real-World Production Scenarios](#4-12-real-world-production-scenarios)
   - [Scenario 1: Standard GitHub Issue End-to-End Fix (Intake to Honest Draft PR)](#scenario-1-standard-github-issue-end-to-end-fix-intake-to-honest-draft-pr)
   - [Scenario 2: PR Review / CI / QA Feedback → 4-Track Incremental `revise`](#scenario-2-pr-review--ci--qa-feedback--4-track-incremental-revise)
   - [Scenario 3: Stopping Bad Patches Before Coding — L0 Architectural Elimination (`ARCHITECTURE_CHOICE`)](#scenario-3-stopping-bad-patches-before-coding--l0-architectural-elimination-architecture_choice)
   - [Scenario 4: Catching Fake Tests with Zero LLM Tokens — Deterministic Test Quality & Mutation Audit (`verify-tests`)](#scenario-4-catching-fake-tests-with-zero-llm-tokens--deterministic-test-quality--mutation-audit-verify-tests)
   - [Scenario 5: Polyglot Monorepos (TS + Go + Python + Java) & Cross-Package Escalation](#scenario-5-polyglot-monorepos-ts--go--python--java--cross-package-escalation)
   - [Scenario 6: Full-Stack E2E Verification with Postgres / Redis / Browser (`ephemeral` Mode)](#scenario-6-full-stack-e2e-verification-with-postgres--redis--browser-ephemeral-mode)
   - [Scenario 7: Handling `STOP` & Human Red-Line Authority (`waive` / `accept` / `decide`)](#scenario-7-handling-stop--human-red-line-authority-waive--accept--decide)
   - [Scenario 8: High-Velocity Main Branches — Automatic Drift Protection (`base_drift` & `STALE_BASE`)](#scenario-8-high-velocity-main-branches--automatic-drift-protection-base_drift--stale_base)
   - [Scenario 9: Validating "Not a Bug / Fixed on Main / By Design" (`T0` Non-Code Fast Track)](#scenario-9-validating-not-a-bug--fixed-on-main--by-design-t0-non-code-fast-track)
   - [Scenario 10: Air-Gapped / Offline / Pre-Issue Local Debugging (`--offline`)](#scenario-10-air-gapped--offline--pre-issue-local-debugging---offline)
   - [Scenario 11: Slashing Latency & Token Cost — 2-Hop Context Packs, Smart Delta Packs & Role Routing (`pack` & `[models]`)](#scenario-11-slashing-latency--token-cost--2-hop-context-packs-smart-delta-packs--role-routing-pack--models)
   - [Scenario 12: Compounding Engineering Memory & Objective Telemetry (`harvest --promote-checklists` & `scorecard`)](#scenario-12-compounding-engineering-memory--objective-telemetry-harvest---promote-checklists--scorecard)
5. [Reading Your Audit Trail: Honest Verdict Labels & Ticket Workspace Anatomy](#5-reading-your-audit-trail-honest-verdict-labels--ticket-workspace-anatomy)
6. [`.fixctl.toml` Configuration Cookbook](#6-fixctltoml-configuration-cookbook)
7. [Quick-Reference Cheat Sheets (GitHub Comment Commands & CLI Overview)](#7-quick-reference-cheat-sheets-github-comment-commands--cli-overview)
8. [Troubleshooting & Incident Runbook (FAQ)](#8-troubleshooting--incident-runbook-faq)

---

## 1. The Mental Model: Why You Can Finally Trust AI on Production Bugs

Three rules explain the entire operating model:

1. **Configure once per repo**: Run `fixctl init` + `fixctl setup <runtime>` + `fixctl doctor`, commit `.fixctl.toml` and runtime hooks, and every developer on the team shares identical production guardrails.
2. **AI does judgment; deterministic code enforces law**: In daily work, you trigger `/fixctl #418` (or ask in plain language). The bundled Skill orchestrates **6 isolated subagent roles** (`reproducer`, `diagnoser`, `scanner`, `fixer`, `reviewer`, `harvester`) while `fixctl` enforces gates in pure Python. **Agents cannot edit `state.json`, loosen frozen ACs, alter blind reviews, or fabricate a `Fixed` label.**
3. **Zero interruption until a real red-line decision (`STOP`)**: Every ticket executes inside `.fixctl/worktrees/<TICKET>`, leaving your current branch untouched. Humans only step in for genuine accountability boundaries — architectural choices, waiving High/Critical review findings, accepting unverified gaps, resolving main-branch drift, and merging the Draft PR.

```text
┌────────────────────────────────────────────────────────────────────────────┐
│  Human Engineer: Trigger / Architecture & Red-Line Decisions / Merge PR    │
└───────────────────────────────┬────────────────────────────────────────────┘
                                │ /fixctl #418 (or natural language)
                                ▼
┌────────────────────────────────────────────────────────────────────────────┐
│  /fixctl Skill Orchestrator + 6 Isolated Subagent Roles                    │
│  reproducer · diagnoser · scanner · fixer · blind reviewer · harvester     │
└───────────────────────────────┬────────────────────────────────────────────┘
                                │ Governed by deterministic gates + hooks
                                ▼
┌────────────────────────────────────────────────────────────────────────────┐
│  fixctl Deterministic Control Plane (Python 3.12+ stdlib, <40ms startup)   │
│  • Atomic state.json engine        • SHA-256 frozen ACs & repro scripts    │
│  • Git-verified file:line@sha      • Cryptographic Agent Seals             │
│  • Objective T0–T3 risk escalation • verify-tests mutation & leak auditor  │
│  • Same-script Base RED -> Fix GRN • Drift guard + zero-FP privacy scanner │
└───────────────────────────────┬────────────────────────────────────────────┘
                                ▼
             Draft PR + Honest Epistemic Label + Auditable Evidence Table
```

---

## 2. Day-0 Team Rollout Guide (5-Minute Setup & 3-Week Adoption Path)

### 2.1 One-Time Setup

```bash
# 1. Install CLI + bundled universal Skill Pack (Python 3.12+, zero third-party deps)
uv tool install git+https://github.com/xiudongy/fixctl.git

# 2. Auto-detect single-repo or monorepo stack, write .fixctl.toml, add .fixctl/ to .gitignore
fixctl init

# 3. Install /fixctl Skill, slash entrypoint, subagent roles & PreToolUse/SubagentStop/Stop hooks
fixctl setup claude        # Claude Code
# fixctl setup codex       # OpenAI Codex
# fixctl setup antigravity # Antigravity (AGY)

# 4. Verify environment, binaries, config, and guardrail readiness
fixctl doctor
```

### 2.2 Runtime Entrypoints & `--scope` Choice

| Runtime | Project Scope *(Team Default)* | User Scope *(Personal Multi-Repo)* | Installed Files | Chat Trigger |
| --- | --- | --- | --- | --- |
| **Claude Code** | `fixctl setup claude` | `fixctl setup claude --scope user` | `.claude/skills/fixctl/`<br>`.claude/commands/fixctl.md`<br>6 `.claude/agents/fixctl-*.md`<br>`.claude/settings.json` (`FIXCTL_AGENT_SEALS=1` + hooks) | `/fixctl #418` |
| **OpenAI Codex** | `fixctl setup codex` | `fixctl setup codex --scope user` | `.codex/skills/fixctl/`<br>`.codex/prompts/fixctl.md`<br>`.codex/hooks.json` | `/prompts:fixctl #418`<br>or `$fixctl` |
| **Antigravity (AGY)** | `fixctl setup antigravity` | `fixctl setup antigravity --scope user` | `.agents/skills/fixctl/`<br>`.agents/workflows/fixctl.md`<br>`.agents/hooks.json` | `/fixctl #418` |

> **Pro Tip — Hydrating Isolated Worktrees Automatically**:
> If your repo requires `node_modules` or `.venv` in fresh git worktrees, set `worktree_setup_cmd` in `.fixctl.toml` once — `fixctl` automatically runs it in both ticket worktrees and temporary detached `base` worktrees:
> ```toml
> [project]
> worktree_setup_cmd = "pnpm install --frozen-lockfile --prefer-offline"
> # or Python/uv:
> # worktree_setup_cmd = "uv sync --frozen --offline"
> ```

### 2.3 Progressive 3-Week Team Rollout

| Week | Governance Profile | What to Turn On | Immediate Win |
| --- | --- | --- | --- |
| **Week 1 (Pilot)** | `profile = "lean"` | Run 3–5 low-risk bugs end-to-end | Zero-friction confidence in worktree isolation & `base RED → fix GREEN` proof |
| **Week 2 (Standard)** | `profile = "standard"` *(default)* | Commit `.fixctl.toml` + runtime hooks; enable parallel blind reviews & Agent Seals | Eliminates self-review bias and fake tests; cuts PR review time dramatically |
| **Week 3+ (Core Prod)** | `profile = "strict"` + `ephemeral` | Lock non-bypassable seals on billing/auth repos; add custom `extra_risk_patterns`; run weekly `harvest --promote-checklists` | Audit-ready compliance + compounding domain checklists that prevent repeat bug classes |

---

## 3. Zero-Memorization Daily UX (Natural Language & `/` Entrypoints)

You never need to memorize control-plane CLI flags. Speak naturally or use `/` shortcuts inside Claude Code, Codex, or Antigravity:

| Goal | Plain-Language Request | `/` Shortcut | Orchestrated Behind the Scenes |
| --- | --- | --- | --- |
| **Fix a production issue** | *"Use fixctl to fix https://github.com/org/repo/issues/418 and open a Draft PR once verified."* | `/fixctl https://github.com/org/repo/issues/418` | `intake → repro → diagnose → scope → fix → parallel blind review → verify → publish` |
| **Address PR review / QA** | *"A reviewer on PR #419 asked to handle empty carts and negative tax rates. Run an incremental fixctl revise."* | `/fixctl revise GH-418 Handle empty cart & negative tax` | `revise --source review` (4-track floor + base-proof reuse) → `next` → `publish` |
| **Resume after GitHub reply** | *"I replied with `/fixctl accept NV-a1b2` on PR #419 (URL). Resume GH-418."* | `/fixctl resume GH-418 <comment-url>` | `resume --reply <url>` (verified human check) → `next` → `publish` |
| **Inspect progress** | *"Where is GH-418 right now? Any open review findings or blockers waiting on me?"* | — | `status GH-418` + summary of `state.json` / `review-*.json` |
| **Verify non-bug (`T0`)** | *"Check if #502 is already fixed on main or works as designed — don't edit code, post verified evidence."* | `/fixctl #502` | `intake → repro → classify --t0 → blind conclusion review → issue comment` |
| **Offline local bugfix** | *"Fix a local bug offline with fixctl: average() divides by zero on empty arrays."* | `/fixctl BUG-101 --offline Fix divide-by-zero on empty array` | `intake --offline` → full governed loop → local `render/pr_body.md` |
| **Metrics & retrospectives** | *"Summarize recent fixctl scorecards, mutation kill rates, and promote recurring patterns to checklists."* | — | `scorecard --all` + `harvest --all` + `harvest <T> --promote-checklists` |

---

## 4. 12 Real-World Production Scenarios

### Scenario 1: Standard GitHub Issue End-to-End Fix (Intake to Honest Draft PR)

**Situation**: Production alerts fire because a coupon exceeding the cart subtotal creates a negative order total (`#418`).

**What you type**:
```text
/fixctl https://github.com/org/repo/issues/418
```

**What happens autonomously (with full audit trail)**:
1. **`intake`**: Fetches `#418` into `preflight.json`, locks `origin/main` as `base_sha`, creates `.fixctl/worktrees/GH-418` on `fix/gh-418`, and runs `worktree_setup_cmd` if configured. Your primary working tree is untouched.
2. **`repro`**: `fixctl-reproducer` authors `ac.json` (`AC-1` defect + `AC-2` normal checkout guard) and repro checks, proves `AC-1 = fail` and `AC-2 = pass` on `base`, and **SHA-256 freezes** `ac.json` and `repro/`.
3. **`diagnose`**: `fixctl-diagnoser` writes `diagnosis.json` with `first_wrong_decision` (`src/billing/pricing.ts:42@a9f31c2`). `gate_diagnose` runs `git show` to verify the file and line exist on locked `base`.
4. **`scope`**: `fixctl-scanner` runs `fixctl scan` for sibling discount sites, classifies every hit (`same` / `related` / `false_positive`), writes `scope.json`, and gets a sealed blind `P1-plan` review (`standard`/`strict`).
5. **`fix`**: Engine generates `context-pack-fix.md` (2-hop callers + matched `.fixctl/checklists/`). `fixctl-fixer` commits the minimal fix + tests (`SubagentStop` seals the commit SHA), then runs `fixctl risk` (hits `money_billing` → escalates to `T2`), `fixctl related` (runs related tests with base comparison to filter pre-existing flakes), and `fixctl verify-tests`.
6. **`review`**: Dispatches **`R1-attack`** and **`R1-tests`** blind reviewers in parallel — neither reads fixer prose or `facts.md`. Any `High`/`Critical` finding forces a new fixer commit (cannot be deferred without human `waive`).
7. **`verify`**: Runs the **exact same frozen script** against detached `base` (`RED`) and `fix` (`GREEN`), confirming `AC-1: fail → pass` and `AC-2: pass → pass`.
8. **`publish`**: Checks `origin/main` for overlapping file drift (`STALE_BASE`), scans outbound text against `.env` secrets + token regexes (`fixctl render`), pushes the branch, opens a **Draft PR**, posts the verified Issue summary, and runs `harvest`.

**Result**: You review a concise Draft PR stamped **`Fixed`** with machine-verified evidence, then click **Merge** yourself.

---

### Scenario 2: PR Review / CI / QA Feedback → 4-Track Incremental `revise`

**Situation**: A teammate reviews PR `#419` and requests: *"Extract `clampDiscount` into a helper and add negative tax rate coverage."* Re-running `intake`, `repro`, and `diagnose` from scratch would waste time.

**Option A (From chat)**:
```text
/fixctl revise GH-418 Extract clampDiscount helper and handle negative tax rate
```

**Option B (Teammate comments directly on GitHub PR, you resume)**:
Teammate writes on PR `#419`:
```text
/fixctl revise unit: Extract clampDiscount helper without changing behavior
```
You paste the comment URL in chat:
```text
/fixctl resume GH-418 https://github.com/org/repo/pull/419#issuecomment-123456789
```

**How `fixctl` prevents sneaky regressions during "small review tweaks" (4-Track Objective Floor)**:

| Track | Applies When (`baseline_head..head`) | Steps Executed | Automatic Escalation Floor |
| --- | --- | --- | --- |
| **`lite`** | Test files only (`0` prod files changed) | `fix → publish` (inherits baseline `Fixed` proof) | Touching any prod file escalates to `unit+` |
| **`unit`** | Non-sensitive prod refactor inside existing `baseline_packages` | `fix → review (recheck) → publish` (`--no-ai-review` optional for humans) | **Soft Floor**: touching `auth_permission`, `money_billing`, `concurrency_lock`, `destructive_delete`, or contracts escalates to `proof` (unless human explicitly passes `--no-proof`) |
| **`proof`** *(default)* | Business logic or sensitive-domain changes | `fix → review → verify → publish` (**reuses SHA-256 verified `base` proof**, re-runs only `fix`!) | Breaking any Guard AC trips Hard Floor → `full` |
| **`full`** | **Hard Floor (non-bypassable)** | Reopens `scope → fix → review → verify → publish` | Triggered by DB migrations, touching a new monorepo package outside `baseline_packages`, breaking a Guard AC, or `--escalate` |

---

### Scenario 3: Stopping Bad Patches Before Coding — L0 Architectural Elimination (`ARCHITECTURE_CHOICE`)

**Situation**: Many production bugs stem from a fragile legacy shim even though a clean standard utility already exists elsewhere in the repo. Ungoverned agents either slap a band-aid on the shim or perform an unauthorized mega-refactor.

**How `fixctl` handles it cleanly before a single line of code is edited**:
1. During `diagnose`, if `fixctl-diagnoser` finds concrete in-repo evidence for eliminating the root mechanism, it populates `premise_check` in `diagnosis.json` with `elimination_viable: true`, `existing_alternative`, `option_a_local`, and `option_b_architectural`.
2. `gate_diagnose` verifies all three fields are concrete, then pauses cleanly with **`STOP: architecture_choice`** — laying out Option A (local fix) vs. Option B (architectural elimination).
3. **You decide** in your terminal (or via GitHub comment):
   ```bash
   fixctl accept GH-418 architecture --reason "option_b: replace legacy shim with existing Money.clamp()"
   ```
   Then run `/fixctl resume GH-418` in chat. Downstream `scope` and `fixer` follow your chosen architecture with full audit attribution.

---

### Scenario 4: Catching Fake Tests with Zero LLM Tokens — Deterministic Test Quality & Mutation Audit (`verify-tests`)

**Situation**: Coding agents frequently write tests that look convincing in code review but fail silently in reality — passing on unfixed `base` (tautology), hanging on unbounded `await` (deadlock), leaking Node globals, or leaving half of the production diff hunks untested.

**Deterministic 3-layer audit (`fixctl verify-tests <TICKET>`)**:
```bash
fixctl verify-tests GH-418
# VERIFY-TESTS: GH-418 passed=True (tests=2, base_fast_fail=True, mutants_killed=3/3) -> .fixctl/tickets/GH-418/test-quality.json
```
1. **Head Run + JS Leak Guard**: Executes changed tests on `head`; automatically injects a Node `--import` leak guard to flag **`GLOBAL_LEAK`** and **`UNHANDLED_REJECTION`**.
2. **Base Fast-Fail Check**: Overlays changed tests onto a detached `base` worktree under a strict timeout (`verify_tests_timeout_seconds = 15`):
   - Passes on `base` → **`TAUTOLOGY_ON_BASE`** (High severity: test never exercised the defect!)
   - Times out → **`DEADLOCK_ON_BASE`** (replace unbounded waits with bounded assertions)
   - Fails fast → `base_fast_fail = true`
3. **Hunk-Level Mutation Verification**: Splits production diffs into individual hunks and reverse-applies each hunk (`git apply -R`) one by one on a detached `head` worktree. If reverting a production hunk still passes all changed tests, `fixctl` reports **`SURVIVED_MUTANT`** with exact `file:start-end` lines!

---

### Scenario 5: Polyglot Monorepos (TS + Go + Python + Java) & Cross-Package Escalation

**Situation**: One monorepo holds a TypeScript frontend (`apps/web`), Go API (`services/api`), and Python billing worker (`services/worker`).

Running `fixctl init` auto-detects `pnpm-workspace.yaml`, `package.json workspaces`, `go.work`, and `apps/*` / `packages/*` / `services/*`:
```toml
version = 1

[project]
name = "acme-monorepo"
default_branch = "main"
worktree_setup_cmd = "pnpm install --frozen-lockfile --prefer-offline"

[[packages]]
name = "apps-web"
path = "apps/web"
preset = "typescript"
test_cmd = "pnpm exec vitest run --reporter=junit --outputFile={junit}"
related_cmd = "pnpm exec vitest related {files} --run --reporter=junit --outputFile={junit}"

[[packages]]
name = "services-api"
path = "services/api"
preset = "go"
test_cmd = "go test -json ./..."

[[packages]]
name = "services-worker"
path = "services/worker"
preset = "python"
test_cmd = "uv run pytest -q --junitxml={junit}"
related_cmd = "uv run pytest -q --junitxml={junit} {files}"
```
- **Scoped regression speed**: Editing only `services/api` runs related Go tests exclusively in `services/api` with package-relative paths.
- **Cross-package `T3` escalation**: Production changes spanning **`>= 2` packages** automatically escalate to **`T3`**.
- **Hard Floor on revision**: Expanding a `revise` patch into a package outside `baseline_packages` trips the Hard Floor and reopens `scope`.

---

### Scenario 6: Full-Stack E2E Verification with Postgres / Redis / Browser (`ephemeral` Mode)

**Situation**: A race condition only reproduces against a real Postgres transaction lock or Redis TTL.

**1. Configure `ephemeral` lifecycle in `.fixctl.toml`** (auto-detected if `docker-compose.test.yml` exists at repo root):
```toml
[verifier]
mode = "ephemeral"
timeout_seconds = 600
up = "docker compose -f docker-compose.test.yml -p fixctl-{run_id} up -d --wait"
health = "curl -sf http://127.0.0.1:{port}/healthz"
health_retries = 30
health_interval_seconds = 2.0
down = "docker compose -f docker-compose.test.yml -p fixctl-{run_id} down -v"
```
Placeholders `{run_id}`, `{port}`, `{worktree}`, `{side}`, `{ticket}` and environment variables `FIXCTL_RUN_ID`, `FIXCTL_PORT`, `FIXCTL_WORKTREE`, `FIXCTL_SIDE`, `FIXCTL_TICKET`, `FIXCTL_TICKET_DIR`, `FIXCTL_AC_LOG` are injected automatically.

**2. Emit structured `ac.jsonl` from `repro/run.sh`** (exact schema: `ac`, `status`, `level`, optional `detail`):
```bash
#!/usr/bin/env bash
set -euo pipefail

resp=$(curl -sS -w "\n%{http_code}" -X POST "http://127.0.0.1:${FIXCTL_PORT}/api/checkout" \
  -H 'Content-Type: application/json' -d '{"subtotal":1000,"coupon":1500}')
code=$(echo "$resp" | tail -n1)
body=$(echo "$resp" | sed '$d')

if [ "$code" = "200" ] && echo "$body" | grep -q '"total":0'; then
  echo '{"ac":"AC-1","status":"pass","level":"api","detail":"HTTP 200 total=0"}' >> "$FIXCTL_AC_LOG"
else
  echo "{\"ac\":\"AC-1\",\"status\":\"fail\",\"level\":\"api\",\"detail\":\"HTTP ${code} body=${body}\"}" >> "$FIXCTL_AC_LOG"
fi
```
**Guaranteed teardown**: Even if `up` partially fails, `health` times out, or checks crash, `try / finally` **always executes `down`** to remove isolated containers and volumes.

---

### Scenario 7: Handling `STOP` & Human Red-Line Authority (`waive` / `accept` / `decide`)

When a red-line decision arises, `fixctl` issues a typed `STOP` rather than letting AI guess:

- **Waive a High/Critical blind-review finding** (from your own local shell — blocked for agents):
  ```bash
  fixctl waive GH-418 review \
    --finding R1-attack:F1 \
    --reason "Legacy webhook payload format kept for v1 clients until Q3 deprecation"
  ```
  Scoped strictly to the current `head_sha` and finding ID; never silently carries over to new commits.
- **Accept an unverified item (`NV-xxxx`) or open point (`OP-xxxx`)** via GitHub PR/Issue comment (must be a real human GitHub `User` with `OWNER`/`MEMBER`/`COLLABORATOR` association; bots, `agent_accounts`, fenced code blocks, and blockquotes are rejected/ignored):
  ```text
  /fixctl accept NV-a1b2: Stripe webhook signature verified manually in staging
  ```
  Then resume in chat: `/fixctl resume GH-418 <comment-url>`.
- **Decide reachability of an `unproven` / `not_on_page` AC**:
  ```text
  /fixctl decide AC-2 unproven no: External payment sandbox unreachable in CI; verified in staging
  ```

---

### Scenario 8: High-Velocity Main Branches — Automatic Drift Protection (`base_drift` & `STALE_BASE`)

On busy repositories where `main` advances dozens of times a day, `fixctl` protects you twice:
1. **Pre-fix `base_drift` auto-sync**: Before the first fix commit, if `origin/<default_branch>` modifies code within `±10` lines of any cited `diagnosis.json` or `scope.json` site, `fixctl next` resets the clean worktree to latest `main` and reopens `repro / diagnose / scope`.
2. **Pre-publish `STALE_BASE` guard**: Before pushing a PR, `fixctl publish` automatically checks for branch drift (also runnable manually via `fixctl drift GH-418 --fetch`). If `origin/<default_branch>` touched overlapping files (or moved beyond `governance.drift_max_commits`), publish stops cleanly with **`STOP: stale_base`** and lists the conflicting commits. Rebase & re-verify (or override explicitly with `fixctl publish GH-418 --allow-drift` if confirmed benign).

---

### Scenario 9: Validating "Not a Bug / Fixed on Main / By Design" (`T0` Non-Code Fast Track)

When investigation proves no code change should be made, classify the ticket into `T0` using one of the **5 valid `Verdict` values**:
```bash
fixctl classify GH-502 --t0 fixed_on_main
# Valid values: by_design | config_or_data | fixed_on_main | duplicate | wontfix
```
- For `by_design`, `config_or_data`, and `fixed_on_main`, `fixctl` still runs an **independent blind `conclusion` review** so an agent cannot lazily dismiss real bugs — then posts a structured evidence comment to the issue without opening an unnecessary PR.
- For `duplicate` and `wontfix`, it routes directly through `intake → publish`.

---

### Scenario 10: Air-Gapped / Offline / Pre-Issue Local Debugging (`--offline`)

Need full governance on a flight, inside an air-gapped network, or before filing a GitHub issue?
1. Set `provider = "local"` under `[tracker]` and `[forge]` in `.fixctl.toml` (or pass `--offline` on `intake`).
2. Trigger `/fixctl BUG-101 --offline Fix divide-by-zero on empty array` in chat.
3. Worktree isolation, frozen ACs, blind reviews, `verify-tests`, and `base` vs `fix` proof all run identically. `publish` writes privacy-checked `render/pr_body.md` and `render/issue_comment.md` locally inside `.fixctl/tickets/BUG-101/`.

---

### Scenario 11: Slashing Latency & Token Cost — 2-Hop Context Packs, Smart Delta Packs & Role Routing (`pack` & `[models]`)

- **Deterministic 2-Hop Context Packs (`fixctl pack`)**: Extracts modified function names and shared state keys (`state.x`, `store.x`, `self.x`), builds a 2-hop caller/state map + recent Git history + `test-quality.json` summary. Fixer packs include matched `.fixctl/checklists/*.md`; reviewer packs use `--blind` to omit fixer notes and checklists.
- **Smart Delta Packs (`delta` vs. `expanded_delta`)**: On rework rounds (`R2+`), `fixctl` generates a compact delta pack scoped to `prev_head..head` — and automatically expands to `expanded_delta` if rework touched new production files or new shared state keys.
- **Role-Aware Model Routing (`[models]`)**: Assign high effort to `diagnoser`, `fixer`, and full `reviewer`; medium effort to `delta_reviewer`; low effort to `harvester`.

---

### Scenario 12: Compounding Engineering Memory & Objective Telemetry (`harvest --promote-checklists` & `scorecard`)

Turn every resolved bug into permanent institutional defense:
```bash
# 1. Promote high-signal blind-review findings into compact <=15-line domain checklists (.fixctl/checklists/*.md)
fixctl harvest GH-418 --promote-checklists

# 2. View objective engineering telemetry across all tickets
fixctl scorecard --all
# GH-418      tier=T2  label=Fixed                     fails=1  rework=1  sec=412
# GH-425      tier=T1  label=Fixed                     fails=0  rework=0  sec=168

# 3. Aggregate cross-ticket facts, recurring defect shapes, and documentation/test gaps
fixctl harvest --all
```
Each `scorecard.json` tracks `first_round_pass`, `rework_count`, `failed_gate_count`, `l0_elimination_triggered`, `drift_detected`, `seals_files_count`, and `test_quality` (mutation kills/survivors).

---

## 5. Reading Your Audit Trail: Honest Verdict Labels & Ticket Workspace Anatomy

### 5.1 Honest Verdict Labels (Computed Strictly from Gate Records)

| Code-Fix Label | Exact Condition | Recommended Merge Action |
| --- | --- | --- |
| **`Fixed`** | All active defect ACs `base=fail → fix=pass`, all guard ACs `pass → pass`, related tests green, blind review settled, CI green, no waivers | Review diff & merge |
| **`Fixed under injected condition`** | Same as `Fixed`, but at least one defect AC used an `injected` fault condition | Confirm injection assumption & accept via `/fixctl accept ...`, then merge |
| **`Unit verified (UI/API not exercised)`** | Defect AC requested `ui`/`api`, but only `unit` level was measured | Smoke-test in staging as needed, then merge |
| **`Partly fixed`** | Proof ran, but a gate was waived, an AC is `unproven`, a guard failed, or CI is `pending` | Inspect `Not Verified / Open Points` & CI before merging |
| **`Not proven`** | Same-script `base` vs `fix` proof missing or failed | **Do not merge** — inspect `verify.json` |

*(Non-code `T0` labels: `Not a defect: works as designed` · `Not a code defect: configuration or data` · `Already fixed on main` · `Duplicate of an existing issue` · `Won't fix`.)*

### 5.2 Ticket Workspace Anatomy (`.fixctl/tickets/<TICKET>/`)

| Artifact | Author | Purpose |
| --- | --- | --- |
| `state.json` | **`fixctl` only** | Authoritative state, locked SHAs, gate log, AC freeze digests, Agent Seals, waivers/acceptances (write-blocked by hook) |
| `preflight.json` | `intake` | Issue metadata, locked base ref, worktree path, package list |
| `ac.json` + `repro/` | `reproducer` | Acceptance criteria & repro scripts (SHA-256 frozen after `repro` gate) |
| `facts.md` | `reproducer` / `diagnoser` | Operational notes (60 lines or 6 KB suggested, indexed when longer) |
| `diagnosis.json` | `diagnoser` | Git-verified `file:line@sha` root cause + optional L0 `premise_check` |
| `scan.json` + `scope.json` | `scanner` | Sibling site scan hits & minimal `fix_plan` |
| `context-pack-*.md/.json` | `fixctl pack` | 2-hop callers, shared state map, delta expansion & checklists |
| `risk.json` + `related.json` | `fixctl` | Objective diff risk escalation & base-compared related test results |
| `test-quality.json` | `fixctl verify-tests` | Base fast-fail/deadlock/tautology, JS leak guard & hunk mutation results |
| `review-*.json` | Blind `reviewer` | Sealed independent findings (`plan`, `attack`, `tests`, `combined`, `conclusion`, `recheck`) |
| `dispositions-<r>.json` | `main` | Per-finding dispositions (`fix` / `defer` / `dispute`) for round `<r>` |
| `verify.json` | `fixctl verify` | Same-script `base` (RED) vs `fix` (GREEN) execution evidence |
| `drift.json` + `ci.json` | `drift` / `publish` | Main-branch drift snapshot & Forge CI check status |
| `harvest.json` + `scorecard.json` | `harvest` / `scorecard` | Reusable `fact`/`shape`/`gap` memory & objective telemetry |
| `render/pr_body.md` & `issue_comment.md` | `fixctl render` | Privacy-checked, deterministically rendered outbound Markdown |

---

## 6. `.fixctl.toml` Configuration Cookbook

### Governance Profiles

| Profile | Plan Review | Code Review | Agent Seals | Best For |
| --- | --- | --- | --- | --- |
| **`lean`** | Skipped on `T1`; enabled on `T2+` | Single `combined` review (`T1`); split on `T2+` | Enforced if `FIXCTL_AGENT_SEALS=1` | Solo repos, internal tools, Week-1 pilots |
| **`standard`** *(default)* | Enabled (`T1`–`T3`) | Parallel blind `attack` + `tests` | Enforced when hooks set `FIXCTL_AGENT_SEALS=1` | Production services & open-source core repos |
| **`strict`** | Enabled (`T1`–`T3`) | Parallel blind `attack` + `tests` | **Hard-locked in code** (`FIXCTL_AGENT_SEALS=0` ignored!) | Finance, payments, auth, healthcare, regulated systems |

### Annotated Reference `.fixctl.toml`

```toml
version = 1

[project]
name = "acme-core"
default_branch = "main"
ticket_dir = ".fixctl/tickets"
worktree_dir = ".fixctl/worktrees"
checklists_dir = ".fixctl/checklists"
worktree_setup_cmd = ""

[tracker]
provider = "github"          # github | local | linear
repo = "org/acme-core"

[forge]
provider = "github"          # github | local
repo = "org/acme-core"
draft_pr = true

[channel]
provider = "github-comments"
human_command_prefix = "/fixctl"
agent_accounts = ["acme-bot-user"]
allowed_associations = ["OWNER", "MEMBER", "COLLABORATOR"]

[governance]
profile = "standard"         # lean | standard | strict
agent_seals = true
max_gate_failures = 3
max_review_rounds = 5
max_plan_rechecks = 5
max_fix_attempts = 2
size_review_files = 2
size_review_lines = 50
facts_max_lines = 60
facts_max_bytes = 6000
related_tests_max = 60
drift_check = true
drift_max_commits = 0
parallel_reviews = true
verify_tests_timeout_seconds = 15
verify_tests_mutation = true

[governance.extra_risk_patterns]
pii_compliance = "\\b(ssn|passport|encrypt_pii|gdpr_erase)\\b"
ledger_settlement = "\\b(settle|reconcile|payout|clearing_batch)\\b"

[models]
main = "main model=inherit effort=medium"
reproducer = "fixctl-reproducer model=inherit effort=medium"
diagnoser = "fixctl-diagnoser model=inherit effort=high"
scanner = "fixctl-scanner model=inherit effort=medium"
fixer = "fixctl-fixer model=inherit effort=high"
reviewer = "fixctl-reviewer model=inherit effort=high"
delta_reviewer = "fixctl-reviewer model=inherit effort=medium"
harvester = "fixctl-harvester model=inherit effort=low"

[privacy]
secret_env_files = [".env", ".env.local"]
[privacy.extra_patterns]
internal_corp_token = "\\bacme_live_[A-Za-z0-9]{24,}\\b"

[verifier]
mode = "worktree"            # worktree | ephemeral
timeout_seconds = 600

[[packages]]
name = "root"
path = "."
preset = "python"            # typescript | python | go | java | custom
test_cmd = "uv run pytest -q --junitxml={junit}"
related_cmd = "uv run pytest -q --junitxml={junit} {files}"
```

---

## 7. Quick-Reference Cheat Sheets (GitHub Comment Commands & CLI Overview)

### Cheat Sheet A: Human GitHub PR / Issue Comment Commands

Post on a top-level line (outside fenced code blocks and `>` blockquotes), then resume via `/fixctl resume <TICKET> <comment-url>`:

```text
/fixctl accept NV-a1b2: Verified webhook signature in staging
/fixctl accept architecture: option_b — migrate to Money.clamp()
/fixctl decide AC-2 unproven no: External sandbox unreachable in CI; covered in staging
/fixctl revise unit: Extract clampDiscount helper and add empty cart test
/fixctl revise proof: Fix negative tax rate handling
/fixctl redo repro
```

### Cheat Sheet B: `fixctl` CLI Commands by Role

| Category | Commands | Purpose |
| --- | --- | --- |
| **Setup & Health** | `init` · `setup <claude\|codex\|antigravity>` · `doctor` | Auto-detect repo, install Skill/roles/hooks, verify readiness |
| **Control Plane** *(composed by Skill)* | `intake` · `classify` · `next` · `done` · `status` · `stop` · `resume` · `revise` | State machine, gates, T0 classification, 4-track revisions |
| **Deterministic Audits** | `verify` · `verify-tests` · `risk` · `related` · `scan` · `drift` · `pack` | Base-vs-fix proof, mutation/leak test audit, risk tiering, drift & 2-hop packs |
| **Output & Publishing** | `render` · `publish [--dry-run] [--allow-drift]` | Privacy scan, deterministic PR/comment render, Draft PR creation |
| **Human-Only Red Lines** *(hook-blocked for AI)* | `waive` · `accept` · `decide` | Scoped review waivers, NV/OP/architecture acceptance, AC reachability decisions |
| **Memory & Telemetry** | `harvest [--all] [--promote-checklists]` · `scorecard [--all]` | Promote domain checklists & track engineering quality scorecards |

---

## 8. Troubleshooting & Incident Runbook (FAQ)

| Symptom / Error | Root Cause | Resolution |
| --- | --- | --- |
| **`GATE FAIL: cannot pass <step> out of order`** | Attempted to skip a prerequisite step. | Run `fixctl next <TICKET>` and complete the required preceding step. |
| **`missing fixer seal` / `modified after the reviewer finished`** | Main agent committed code or edited `review-*.json` outside the isolated subagent lifecycle. | Verify `fixctl setup <runtime>` installed subagents & hooks, then re-run that role cleanly. |
| **`ac.json changed after repro freeze`** | Acceptance criteria or `repro/` scripts were modified after `repro` passed. | If ACs genuinely need revision, reopen explicitly with `fixctl resume <TICKET> --redo repro`. |
| **`STOP: architecture_choice`** | Diagnoser surfaced an evidence-backed architectural elimination option (L0). | Review Option A vs Option B, run `fixctl accept <T> architecture --reason "option_a|option_b: ..."`, then `/fixctl resume <T>`. |
| **`STOP: stale_base`** | `origin/<default_branch>` modified overlapping files since `base_sha`. | Rebase worktree onto latest default branch and re-verify (or override with `fixctl publish <T> --allow-drift` if verified safe). |
| **`VERIFY-TESTS: TAUTOLOGY_ON_BASE` / `SURVIVED_MUTANT`** | Changed tests pass on unfixed `base`, or reverting a prod diff hunk doesn't fail any test. | Strengthen test assertions so every defect fails fast on `base` and kills every production diff hunk. |
| **`PRIVACY BLOCKED` (exit `3`)** | Rendered PR/comment matched a local `.env` secret value or known credential pattern. | Scrub sensitive strings from `summary.json` / repro evidence and re-run `fixctl render`. |
| **`PERMISSION DENIED: Comment author ...`** | Comment came from a bot, `agent_accounts`, or an unpermitted `author_association`. | Have an authorized human (`OWNER`/`MEMBER`/`COLLABORATOR`) post the `/fixctl ...` reply. |
| **Hook blocked `git add .` / `--force` / `--no-verify` / `gh pr merge` / `fixctl waive`** | `PreToolUse` production guardrail working as intended. | Stage files explicitly by name; humans execute `waive` locally and merge PRs in GitHub UI. |
| **`STOP: gate_stuck` / `second_fix_failed`** | Step failed `max_gate_failures` (3) times or rework exceeded `max_fix_attempts` (2). | Inspect failure reasons in `state.json`, provide human guidance, and resume via `fixctl resume <T> --redo <step>`. |
