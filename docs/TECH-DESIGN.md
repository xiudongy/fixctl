# `fixctl` Technical Design Document (v1.0)

> This document specifies the internal architecture, module contracts, data schemas, state invariants, adapter protocols, and security guardrails of `fixctl`.

---

## 1. Architectural Overview

`fixctl` follows a strict **Hexagonal (Ports & Adapters)** architecture with **zero external runtime dependencies** in the core package:

```text
┌──────────────────────────────────────────────────────────────────────┐
│  CLI (`fixctl/cli.py`) & Guardrail Hook (`fixctl/core/hook.py`)      │
├──────────────────────────────────────────────────────────────────────┤
│  Core Control Plane Kernel (`fixctl/core/`) — Pure Stdlib            │
│  ┌──────────┐ ┌──────────┐ ┌───────────┐ ┌──────────┐ ┌───────────┐  │
│  │  config  │ │  state   │ │  engine   │ │  gates   │ │  risk     │  │
│  ├──────────┤ ├──────────┤ ├───────────┤ ├──────────┤ ├───────────┤  │
│  │acceptance│ │   risk   │ │  related  │ │  seals   │ │  revise   │  │
│  ├──────────┤ ├──────────┤ ├───────────┤ ├──────────┤ ├───────────┤  │
│  │  label   │ │ privacy  │ │  render   │ │ harvest  │ │ scorecard │  │
│  └──────────┘ └──────────┘ └───────────┘ └──────────┘ └───────────┘  │
├──────────────────────────────────────────────────────────────────────┤
│  Adapter Ports (`fixctl/adapters/protocols.py`)                      │
│  • TrackerAdapter   -> github.py | local.py | linear.py (ext stub)   │
│  • ForgeAdapter     -> github.py | local.py                          │
│  • ChannelAdapter   -> github_comments.py | cli.py                   │
│  • VerifierBackend  -> worktree.py | ephemeral.py                    │
│  • StackDetector    -> presets.py (TS/JS, Python, Java, Go, Custom)  │
│  • RuntimeAdapter   -> claude.py | codex.py | antigravity.py         │
├──────────────────────────────────────────────────────────────────────┤
│  Bundled Universal Skill Pack (`fixctl/skill/`)                      │
│  SKILL.md · rules.md · steps/*.md · roles/*.md · runtimes/*.md       │
└──────────────────────────────────────────────────────────────────────┘
```

### Key Design Decisions
- **Pure Python 3.12+ Stdlib Core**: Uses `tomllib`, `dataclasses`, `subprocess`, `pathlib`, `hashlib`, `xml.etree.ElementTree`, `shlex`, `json`, `re`, `fcntl`. Zero third-party install friction; instant startup (`< 40ms`).
- **Atomic State Transactions**: `TicketStore` uses `fcntl.flock` + write-to-temp + `os.replace` so concurrent CLI/hook processes never corrupt `state.json`.
- **Subprocess Safety**: Every external command (`git`, `gh`, test runners, lifecycle hooks) executes with `stdin=subprocess.DEVNULL`, explicit timeouts, and bounded output capture.

---

## 2. Ticket Workspace Layout

Each ticket lives in `<ticket_dir>/<TICKET_ID>/`:

```text
.fixctl/tickets/GH-418/
├── state.json              # Authoritative state (ONLY fixctl writes this)
├── preflight.json          # Repo/base/tracker snapshot from intake
├── ac.json                 # Acceptance criteria (frozen after repro gate)
├── facts.md                # Concise how-to facts (<= 60 lines, <= 6 KB)
├── decisions.md            # Human/technical decision log
├── repro/
│   └── run.sh              # Executable check script emitting ac.jsonl (optional if test-only)
├── diagnosis.json          # Evidence-cited root cause (file:line@sha)
├── scan.json               # Language-agnostic rg same-defect scan output
├── scope.json              # Classified hits, fix_plan, guard ACs
├── risk.json               # Diff stats, risk patterns, contract/migration flags
├── verify.json             # Base RED vs Fix GREEN execution records
├── related.json            # Ring 1/2/3 related regression test records
├── ci.json                 # Forge CI status on current head
├── review-<id>.json        # Independent blind reviewer output (sealed)
├── dispositions-<r>.json   # Main agent dispositions for round <r> findings
├── summary.json            # Structured summary + open_points
├── harvest.json            # Candidate facts/shapes/gaps collected at close
├── scorecard.json          # Step timing, rework, gate failure telemetry
└── render/
    ├── pr_body.md          # Deterministic PR description (privacy checked)
    ├── issue_comment.md    # Deterministic issue summary comment
    └── manifest.json       # Publication receipts & hashes
```

---

## 3. Core Data Contracts & Schemas

### 3.1 `state.json` (`TicketState`)
```json
{
  "version": "1.0.0",
  "ticket": "GH-418",
  "title": "Invoice total rounds half-up inconsistently",
  "base_sha": "a9f31c2...",
  "head_sha": "d4e89b1...",
  "branch": "fix/gh-418",
  "worktree": "/abs/path/.fixctl/worktrees/GH-418",
  "review_reasons": ["contract change"],
  "conclusion": null,
  "run": { "id": "session-123", "claimed_at": "2026-12-05T00:00:00Z" },
  "stopped": null,
  "gates": [
    { "step": "intake", "passed": true, "head": null, "at": "...", "details": {} }
  ],
  "attempts": { "repro": 1, "fix": 1 },
  "review_rounds": 1,
  "reviews": [
    { "id": "R1-attack", "kind": "attack", "round": 1, "head": "d4e89b1...", "file": "review-R1-attack.json" }
  ],
  "seals": {
    "files": { "review-R1-attack.json": { "sha256": "...", "agent": "reviewer-1", "at": "..." } },
    "heads": [ { "sha": "d4e89b1...", "agent": "fixer-1", "at": "..." } ]
  },
  "waivers": [],
  "decisions": [],
  "acceptances": [],
  "active_revision": null,
  "revisions": [],
  "facts": {}
}
```

### 3.2 `ac.json` (Frozen Acceptance Criteria)
```json
{
  "frozen_at": "2026-12-05T00:05:00Z",
  "check_sha256": "...",
  "items": [
    {
      "id": "AC-1",
      "kind": "defect",
      "description": "Invoice subtotal with 3 decimal cents rounds consistently",
      "level": "unit",
      "injected": null,
      "unproven": null
    },
    {
      "id": "AC-2",
      "kind": "guard",
      "description": "Zero-tax invoices remain unchanged",
      "level": "unit"
    }
  ]
}
```
- **Freeze Invariant**: Once `repro` passes, `ac.json` items of `kind == "defect"` and the check script SHA-256 are frozen in `state.facts["ac_freeze"]`. Any subsequent tampering fails `scope`, `fix`, and `verify` gates unless explicitly reopened via `resume --redo repro`.
- **Standard Check Output (`ac.jsonl`)**: Each line emitted by a check script or JUnit bridge is `{"ac": "AC-1", "status": "pass|fail|skip", "level": "unit|api|ui", "detail": "..."}`.

### 3.3 `diagnosis.json`
```json
{
  "base_sha": "a9f31c2...",
  "first_wrong_decision": {
    "file": "src/billing/invoice.ts",
    "line": 142,
    "sha": "a9f31c2...",
    "why": "Math.round applied before currency scaling causes 0.005 drift"
  },
  "affected_acs": ["AC-1"],
  "evidence": ["tests/invoice.test.ts:48@a9f31c2 reproduces 10.005 -> 10.00"],
  "hypotheses_refuted": []
}
```
- **Base Citation Verification**: `diagnose` gate runs `git cat-file -e <sha>:<file>` and verifies `line` is within file bounds on `base_sha`.
- **Base Drift Detection**: Before the first fix commit, if `origin/<default_branch>` modifies lines within ±10 lines of `first_wrong_decision` or any `fix_plan` site, `engine` updates `base_sha` and reopens `diagnose` + `scope`.

### 3.4 `review-<id>.json`
```json
{
  "review_id": "R1-attack",
  "kind": "attack",
  "head": "d4e89b1...",
  "verdict": "approve|changes_requested",
  "findings": [
    {
      "id": "R1-attack.1",
      "severity": "high|medium|low|note",
      "file": "src/billing/invoice.ts",
      "line": 145,
      "summary": "Negative discount can underflow total",
      "evidence": "Line 145 lacks >= 0 clamp"
    }
  ]
}
```
- **Evidence identity**. For fast verification, a combined or tests reviewer can include the SHA-256 of the reviewed `verify.json` as `evidence_digest`. Without a matching approval, the engine issues an independent evidence task. The publish check compares the digest, input identity, raw log hashes and review artifacts again.
- **Seal Verification**: When the runtime enables seals or the project requires them via `require_seals`, `review` gate verifies `sha256(review_file) == state.seals.files[name].sha256`. Any edit after the reviewer subagent exited fails the gate immediately.
- **Dispositions**: Every non-`note` finding must have a disposition in `dispositions-<round>.json`:
  - `fix` → triggers a new `fix` commit on `worktree`.
  - `defer` → allowed for `low`/`medium` (surfaced as an acceptable item for human sign-off); **refused** for `high`/`critical` unless a verified human `waive` exists.
  - `dispute` → requires evidence; `high`/`critical` disputes trigger an independent tie-break recheck or human stop.

---

## 4. Language-Agnostic Stack & Testing Design

### 4.1 Auto-Detection (`fixctl/adapters/stack/presets.py`)
`fixctl init` inspects the repository root and monorepo workspace manifests:
- **Monorepo discovery**: `pnpm-workspace.yaml`, `package.json` (`workspaces`), `go.work`, `Cargo.toml` (`[workspace]`), `pom.xml` (`<modules>`), `settings.gradle*`, or top-level `packages/*` / `apps/*` / `services/*` with build files.
- **Stack presets**:
  - **TypeScript / JavaScript**: detects `vitest`, `jest`, `node --test`, `pnpm`/`yarn`/`npm` from `package.json` & lockfiles.
  - **Python**: detects `pytest` via `pyproject.toml`, `pytest.ini`, `setup.cfg`, preferring `uv run pytest` when `uv.lock` exists.
  - **Java**: detects Maven (`pom.xml` / `./mvnw`) and Gradle (`build.gradle*` / `./gradlew`), parsing Surefire/Gradle JUnit XML directories.
  - **Go**: detects `go.mod`, using `go test -json ./...` (parsed natively without external `gotestsum`).
  - **Custom**: accepts any shell command template with `{junit}`, `{files}`, `{worktree}` placeholders.

### 4.2 Unified Test Output Parsing
`fixctl/core/test_parser.py` parses three universal formats with zero third-party deps:
1. **JUnit XML** (standard across `pytest --junitxml`, `vitest --reporter=junit`, `jest-junit`, Maven Surefire, Gradle)
2. **Go JSON Test Stream** (`go test -json`)
3. **Structured `ac.jsonl` + Exit Code** (custom repro/guard scripts in any language)

### 4.3 3-Ring Language-Agnostic Related Test Discovery (`fixctl/core/related.py`)
1. **Ring 1 (Direct)**: Test files modified in `base..head`.
2. **Ring 2 (Universal Symbol/File Reference)**: Extract changed production file stems and exported identifier tokens (`def `, `class `, `function `, `export `, `func `, `public class `) from the diff, then run `rg -l` (or `git grep -l` fallback) restricted to `test_globs` within the affected package(s).
3. **Ring 3 (Native Override)**: If the package configures `related_cmd` (e.g., `vitest related {files}`), execute it directly.
4. **Baseline Comparison**: Any test failing on `head` is re-run against a detached `base` worktree; pre-existing failures on `base` are distinguished from newly introduced regressions (`new_failures` fail the `fix` gate; pre-existing failures surface under `Not verified`).

---

## 5. Verifier Backends (`fixctl/adapters/verifier/`)

### 5.1 `WorktreeVerifier` (Level 1 — Default)
- Runs `ac.json` script (`repro/run.sh`) and/or package test suite directly inside:
  - `base`: ephemeral detached `git worktree` at `base_sha` (with `head`'s new regression tests overlaid for RED verification, then cleaned up immediately).
  - `fix`: the ticket's isolated `worktree` at `head_sha`.

### 5.2 `EphemeralVerifier` (Level 2 — Opt-in)
Lifecycle guaranteed by `try / finally`:
1. Allocate unique `run_id = f"{ticket.lower()}-{side}-{short_uuid}"` and free localhost port (`socket.bind(("", 0))`).
2. Export environment: `FIXCTL_TICKET`, `FIXCTL_RUN_ID`, `FIXCTL_SIDE`, `FIXCTL_WORKTREE`, `FIXCTL_PORT`, `FIXCTL_AC_LOG`.
3. Run `up` hook (bounded timeout) → poll `health` hook until ready → execute `repro/run.sh` (and optional `proof/guards.sh`) → collect `ac.jsonl` & artifacts.
4. Always run `down` hook in `finally` (even on crash/timeout) and verify clean exit; log teardown status in `verify.json`.

---

## 6. Adapter Protocols (`fixctl/adapters/protocols.py`)

```python
class TrackerAdapter(Protocol):
    def fetch_issue(self, ticket_ref: str) -> IssueInfo: ...
    def post_comment(self, ticket_ref: str, body: str) -> CommentReceipt: ...


class ForgeAdapter(Protocol):
    def current_pr(self, branch: str) -> PullRequestInfo | None: ...
    def create_or_update_pr(
        self, branch: str, base: str, title: str, body: str, draft: bool = True
    ) -> PullRequestInfo: ...
    def read_ci(self, head_sha: str) -> CiReport: ...


class ChannelAdapter(Protocol):
    def fetch_comment(self, ref: str) -> HumanComment: ...
    def parse_commands(self, body: str) -> list[HumanCommand]: ...
    def is_human_author(self, author: str, agent_accounts: Sequence[str]) -> bool: ...
```
- **MVP Built-in Implementations**:
  - `GitHubTracker`, `GitHubForge`, `GitHubCommentChannel` (via `gh` CLI; clean error messages if unauthenticated).
  - `LocalTracker`, `LocalForge`, `CliChannel` (zero-network local mode for offline runs, air-gapped repos, and deterministic tests).
  - `LinearTracker` scaffolded with exact protocol contract & config stub (`[tracker] provider = "linear"`) so adding Linear takes a single self-contained file with zero kernel changes.

---

## 7. Security, Guardrail Hooks & Privacy

### 7.1 `fixctl hook` (`fixctl/core/hook.py`)
Reads JSON hook event from stdin (`PreToolUse`, `SubagentStop`, `Stop`):
- **`PreToolUse` (exit 2 blocks execution)**:
  - Parses shell command with `shlex` + heredoc stripping into simple command segments.
  - Refuses: `git push --force` / `-f`, `git push ... main|master`, `git push --delete`, `git commit --no-verify`, `gh pr merge`, `git reset --hard` outside ticket worktree, `fixctl waive`, `fixctl accept`, `fixctl decide`, direct edits to `state.json`.
- **`SubagentStop`**:
  - Seals `review-*.json` SHA-256 when a reviewer exits; seals ticket worktree `HEAD` SHA when a fixer exits.
- **`Stop`**:
  - Refuses premature exit of an orchestrator session that still holds an active, unstopped ticket claim (prevents silent abandonment).

### 7.2 Deterministic Privacy Check (`fixctl/core/privacy.py`)
Runs before every `render` and `publish`. Never uses lossy entropy/Luhn guessing (which causes false positives on git SHAs and version strings):
1. **Known Credential Patterns**: AWS Access Keys (`AKIA/ASIA`), PEM Private Keys, JWTs, GitHub Tokens (`ghp_/gho_/github_pat_`), OpenAI/Anthropic/Slack API keys (`sk-`, `xox[abprs]-`), Linear API keys (`lin_api_`), `Bearer ` tokens.
2. **Exact Local Secret Values**: Loads non-trivial values (`len >= 8`) from configured `secret_env_files` (`.env`, `.env.local`, etc.) in memory only.
3. **Zero Echo Rule**: Returns only sorted **category names** (`["github_token", "env_secret"]`) — never prints or logs the matched secret value.

---

## 8. Runtime Setup & Bundled Skill Pack

`fixctl/skill/` is packaged directly inside the Python wheel (`pyproject.toml` package-data) and exposed via `importlib.resources`:
- `SKILL.md` — concise orchestrator contract (runtime-agnostic)
- `rules.md` — universal engineering rules (evidence, worktree, context discipline, human boundaries)
- `steps/{intake,repro,diagnose,scope,fix,review,verify,evidence,publish}.md`
- `roles/{reproducer,builder,scanner,fixer,reviewer,harvester}.md`
- `runtimes/{claude,codex,antigravity}.md`

`fixctl setup <claude|codex|antigravity> [--scope project|user]`:
- Installs/symlinks the bundled skill & role prompts into the runtime's discovery path (`.claude/skills/fixctl`, `.agents/skills/fixctl`, etc.).
- Merges `PreToolUse`, `SubagentStop`, and `Stop` hooks + `FIXCTL_AGENT_SEALS=1` safely into the runtime's settings file without overwriting existing user hooks.
