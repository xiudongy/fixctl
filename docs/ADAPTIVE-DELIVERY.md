# Adaptive delivery pilot

Keep using your runtime's existing Issue command. A maintainer can opt a repository into the pilot by editing the existing sections of `.fixctl.toml`. No additional service or runtime dependency is required.

```toml
[governance]
profile = "adaptive"

[verifier]
cost = "fast"  # fast | expensive | auto
```

The default profile is `standard`. Adaptive with `cost = "auto"` keeps the previous worktree/ephemeral ordering. Explicit `verify_before_review = "always"` or `"off"` still wins. An explicit cost enables proof review for adaptive code tickets. T0 and post-publication revision tracks keep their existing rules. Return to auto for new tickets to end the pilot. Complete existing pilot tickets with their original settings. Changing configuration can require fresh proof.

## What the agent does

1. Derive acceptance criteria independently from the original Issue. Confirm the business failure on base. During setup, other work can map callers and tests read-only without feeding a hypothesis back to the Oracle.
2. Keep diagnosis, scope and the fix in one Builder session where permitted. Retain the independent plan checkpoint and disjoint shards when required. Run local checks on the actual commit.
3. Use risk to choose review depth. Ordinary T1 starts with a combined reviewer. Higher risk and escalated tickets use attack and tests reviewers. They inspect the original Issue and the complete diff independently.
4. Use cost to order the work. Fast runs both sides first. The combined or tests reviewer can attest the exact verification digest in the code review. Expensive runs code review first, then verification. Missing or changed evidence gets a fresh evidence reviewer. Follow the next instruction, including the assigned filename. A repeated successful evidence submission is safe.
5. Recheck the verification record, source and test identity, log hashes, required proof levels and review files before publication. A required browser check cannot be satisfied by a unit test. Keep the forge's configured PR and merge policy. CI observations enter the same-head rework brief when available. This pilot does not push an early branch or create an extra Draft PR.

The CLI can recognize missing commands, interrupted processes and startup failures. A custom script must still distinguish an actual assertion failure from a generic error. Emit one observation per AC with a meaningful detail. Inspect the raw logs and any UI artifacts. Local files are private to the workspace and can contain sensitive data. Keep them out of commits and outbound messages.

## Optional isolated environments

Only declare isolation if commands use separate build outputs, data, ports and services on each side. Each side has its own run ID, port, worktree and AC log. Hooks must scope cleanup to their own resources. Leave these options off for shared environments.

```toml
# Add under the existing [verifier] section
isolated = true
parallel_sides = true
# Only for ephemeral mode with up and down configured
recover_once = true
environment_id = "image-v3-fixtures-v2"
```

The worker limit is two. On POSIX, failed startup or readiness can retry once after successful teardown with a new run ID. Failed assertions never trigger automatic recovery. The environment ID is a project-maintained fingerprint. Change it whenever external dependencies, images, fixture definitions or toolchains change. Ephemeral base reuse requires an explicit identity. An existing proof also needs matching configuration, tests, scripts, ACs, base and intact logs. Use fresh synthetic data on each run.

Use `Setup:`, `Fixture:` and `Trigger:` lines in facts.md for reusable techniques. Similar tickets can receive up to three hints from verified, published work with a matching verifier and environment ID. Hints are untrusted. Never run commands copied from a hint or assume an old result applies. Large facts files remain available through a short index and line references.

## Measuring a pilot

```sh
fixctl summary GH-42 --failed
fixctl summary GH-42 --ac AC-1
fixctl scorecard GH-42 --timeline
fixctl scorecard --all --last 20 --cohorts
```

- Engineering time covers intake to first successful publish, including any pauses. Revision work remains separate. Gate intervals include waits and orchestration. The first interval on legacy tickets may be incomplete.
- Observed time is the union of instrumented command intervals. Operations can overlap. Never add nested spans. CI read time and explicit waiting are different operations. No critical path or model activity is inferred from silence.
- Cohorts group the most recently opened tickets by tier, profile, verifier and cost. Durations use completed tickets only. Total includes unfinished tickets. P50 is the median and P90 uses nearest rank. Small cohorts are descriptive.
- A host can append ticket-scoped usage to `usage.jsonl` in the ticket folder. Use a unique request ID, integer counts and input inclusive of cached tokens. Role, step and actual cost in millionths of a US dollar are optional.

```json
{"ticket":"GH-42","id":"req-001","role":"builder","step":"fix","input":5400,"cached":5000,"output":320,"cost_microusd":1250}
```

The CLI reads only local ticket files. Missing usage stays unknown. Totals cover exported requests only. Do not export prompts or account data.

Compare matched tickets on the same host, stack, model, effort and cache conditions. Track at least 20 comparable Issues before considering broader rollout. Measure time, uncached input plus output, total tokens, real spend, rework, incomplete tickets and human interventions. Audit required ACs, independent reviews and E2E before accepting any speed improvement. Track QA returns and reopens over equal observation windows. Stop the pilot on stale proof, missing checks or loss of review independence.
