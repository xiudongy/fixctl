## Adaptive delivery

Start with `/fixctl <issue>`. Every project uses Adaptive. There is no workflow to select.

| Who | Responsibility |
| --- | --- |
| Human | Define the intended outcome and authority limits. Resolve product ambiguity, consequential architecture choices and explicit risk exceptions. Set merge policy. |
| Agent | Derive acceptance criteria (ACs) from the Issue, reproduce the failure, trace the cause, fix it and test it. Resolve routine problems autonomously. Independent reviewers challenge the full diff and the actual evidence. |
| fixctl | Isolate work, pin the base, freeze ACs and scripts, schedule checks, verify receipts and enforce publication rules. Adapters run commands and interact with the tracker and forge. |

Risk determines review depth. Verification cost determines order. Both schedules require independent review of current proof for code delivery.

## One decision per ticket

Use `fixctl status T --json` or `fixctl summary T --json` for a read-only view of
`next_step`, `passed_steps`, `ready_to_publish` and `blocker`. Readiness means the
local prerequisites passed. Publishing still checks drift, privacy, CI and merge policy.
Only `next` dispatches work. It reconciles upstream changes before allocating a review.

Each revision pins the last published head. A new commit requires local checks,
independent review and verification on that commit. The verifier can reuse base
observations when the frozen inputs, test overlay, runner and logs match.
Migrations, edits outside the previous package set, a broken guard or an explicit
`--escalate` reopen scope. Use `status --json` to inspect the next required step.

The revision CLI now takes `--summary`, optional `--source` and `--ref`, or `--escalate`.
Use `/fixctl revise: <reason>` in a human comment. The old track, retest and bypass
options are removed. Historical fields grant no permission to skip checks. Older
published tickets without an independent evidence receipt can show `Partly fixed`
even when every individual AC passed. This does not change the original publication.

New runtime installs use reproducer, fixer and reviewer. Model overrides apply per role.
Profiles for individual review types, rework, scanner, builder and harvester are retired.
One fixer writes the patch. Independent reviews can still run in parallel.
The `pack` and `harvest` commands have been removed. Use the paths in `next` to inspect
the original scope, review findings and proof. Reviewers inspect the full base-to-head diff.
No new ticket imports historical suggestions. Existing packs and checklists stay on disk.
Remove the ignored settings `governance.parallel_fix_shards`, `governance.auto_harvest_on_publish`
and `project.checklists_dir` from old configurations.
Older runtime files outside the bundled skill are left in place.

## Scheduling

`fixctl done T fix` computes review triggers from the actual diff. `fixctl risk T` is an optional preview.
Use `fixctl classify T --conclusion by_design` for a non-code outcome. The old `--t0` option and
`tracker.close_t0_issue` remain readable. New configurations use `tracker.close_noncode_issue`.
Existing elevated tickets keep separate reviews. Check `review_reasons` in status or summary.
Changes flagged for migration, cross-package edits, contracts, sensitive patterns, size, multiple defect
sites or injected conditions require manual merge even if legacy `forge.auto_merge_max_tier` allowed it.


An ordinary change gets one independent `combined` review covering code and tests. Changes with review triggers and rework split into `attack` and `tests`. A risky plan triggers independent review before edits.

Worktree checks normally run before review. Browser and ephemeral checks run after review. A maintainer can override the cost estimate with `[verifier].cost` (`fast` or `expensive`). Check the selected order with `fixctl doctor --json`. A different order never reduces the required proof level.

The runtime can activate seals via `FIXCTL_AGENT_SEALS=1`. Set `require_seals = true` under `[governance]` to enforce them independently of the environment. Configure a runtime that records seals first.

## What the agent does

1. Derive acceptance criteria independently from the original Issue. Confirm the business failure on base. During setup, other work can map callers and tests read-only without feeding a hypothesis back to the Oracle.
2. The same independent investigator (runtime role `reproducer`) traces the cause and prepares scope before submitting `fixctl done T investigate`. This command checkpoints repro, diagnosis and scope, pausing for human decisions and independent plan review. `next` reports five phases (investigate, fix, review, proof, publish) alongside the original steps for recovery. A separate fixer implements the approved plan. Run local checks on the actual commit.
3. Use risk to choose review depth. An ordinary change starts with a combined reviewer. Higher risk and escalated tickets use attack and tests reviewers. They inspect the original Issue and the complete diff independently.
4. Use cost to order the work. Fast runs both sides first. The combined or tests reviewer can attest the exact verification digest in the code review. Expensive runs code review first, then verification. Missing or changed evidence gets a fresh evidence reviewer. Follow the next instruction, including the assigned filename. A repeated successful evidence submission is safe.
5. Recheck the verification record, source and test identity, log hashes, required proof levels and review files before publication. A required browser check cannot be satisfied by a unit test. Keep the forge's configured PR and merge policy. CI observations enter the same-head rework brief when available.

The CLI can recognize missing commands, interrupted processes and startup failures. A custom script must still distinguish an actual assertion failure from a generic error. Emit one observation per AC with a meaningful detail. Inspect the raw logs and any UI artifacts. Local files are private to the workspace and can contain sensitive data. Keep them out of commits and outbound messages.

## Evidence and reuse

Each AC represents one scenario. See [the observation format](../fixctl/skill/steps/repro.md).
An actionable finding with an explicit `ac` on the current head prevents delivery even if the script passed.
The raw statuses remain visible alongside gaps in `fixctl summary T --failed`. No text matching assigns findings to ACs.
A historical UI observation without a capture is incomplete. Reopen an invalid Oracle before correcting its scripts.
File hashes establish identity. The independent reviewer must still confirm what the browser actually did.

Set `environment_id` only if all external inputs are pinned. With this identity a frozen, unchanged base
can be reused for the first fix. A repeat request can reuse successful full proof or mutation receipts on
the same clean head. A change to the overlay, checks, configuration or referenced files invalidates the
corresponding evidence. Use `fixctl verify T --fresh` or `fixctl verify-tests T --fresh` to bypass reuse.
Without a complete AC dependency map, changed inputs rerun the entire affected side. On POSIX, requests
for verification on a ticket serialize under a separate lock. Read the job result before retrying.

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

## Measuring delivery

```sh
fixctl summary GH-42 --failed
fixctl summary GH-42 --ac AC-1
fixctl scorecard GH-42 --timeline
fixctl scorecard --all --last 20 --cohorts
```

- Engineering time covers intake to first successful publish, including any pauses. Revision work remains separate. Gate intervals include waits and orchestration.
- Observed time is the union of instrumented command intervals. Operations can overlap. Never add nested spans. CI read time and explicit waiting are different operations. No critical path or model activity is inferred from silence.
- Cohorts group the most recently opened tickets by verifier and cost. Durations use completed tickets only. Total includes unfinished tickets. P50 is the median and P90 uses nearest rank. Small cohorts are descriptive.
- A host can append ticket-scoped usage to `usage.jsonl` in the ticket folder. Use a unique request ID, integer counts and input inclusive of cached tokens. Role, step and actual cost in millionths of a US dollar are optional.

```json
{"ticket":"GH-42","id":"req-001","role":"fixer","step":"fix","input":5400,"cached":5000,"output":320,"cost_microusd":1250}
```

The CLI reads only local ticket files. Missing usage stays unknown. Totals cover exported requests only. Do not export prompts or account data.

Compare matched tickets on the same host, stack, model, effort and cache conditions. Track at least 20 comparable Issues before drawing conclusions. Measure time, uncached input plus output, total tokens, real spend, rework, incomplete tickets and human interventions. Audit required ACs, independent reviews and E2E before accepting any speed improvement. Track QA returns and reopens over equal observation windows. Investigate any stale proof, missing checks or loss of review independence.

## Checking a performance fix

The Reproducer chooses controls independently. For example, a selector that never
matches gives a misleading count of zero. Force a slow response, confirm that the
real loading row is detected and independently check that an idle page is quiet.
Declare the checks on the AC in `ac.json` and emit the observations in the same
`ac.jsonl` record as the result.

```json
{"items":[{"id":"AC-1","kind":"defect","description":"No loading flash","level":"ui","controls":["forced","idle"]}]}
```
```json
{"ac":"AC-1","level":"ui","status":"fail","controls":{"forced":true,"idle":true}}
```

Each declared control must be boolean true on both sides. Missing or failed controls
invalidate the observation. Existing ACs can omit controls. Review the actual probe
and logs since the CLI cannot tell how a script measured a control.

If new evidence contradicts a frozen guard, run `fixctl resume GH-42 --redo repro`
before editing. Have the independent Reproducer include the counterexample and
freeze again. The ticket keeps versioned inputs and baseline records in
`oracle-history/<version>/`, including overlaid tests. Reopening archives the
prior state and latest verification. Decisions and waivers stay with the old version.
Log paths remain relative to the ticket. For older tickets only the files still
present at reopen are available. Review the corrected results separately from the
original run. Downstream approvals and the old verification cannot satisfy the new run.

During diagnosis, measure the highest supported demand with realistic fixtures.
A paginated feed should respect cursor, page size and payload size. Compare typical,
dense and mixed layouts. When applicable, include this object in `diagnosis.json`.

```json
{"premise_check":{"capacity":{"required":72,"limit":60,"measurement":"6 columns × 12 rows"},"option_a_local":"Prefetch the next page","option_b_architectural":"Increase the server limit"}}
```

Record payload and latency measurements in the evidence. If required exceeds limit,
both options are mandatory and an unresolved architecture choice stops coding.
Record the human decision against the current diagnosis with
`fixctl accept GH-42 architecture --reason "option_a: prefetch"` before resuming.
If the measurements were wrong, reopen with `--redo diagnose` instead.

### Shorter feedback cycles

- After committing changes that affect test setup, use `fixctl verify-tests GH-42 --preflight`.
  It runs the frozen base probe with the current test overlay and records
  `preflight-base.json`. It leaves `verify.json` and quality receipts alone.
- To split changed tests, configure repository-relative shell globs. The default
  is a single group per package. Commands that cannot select files run once with
  the slow budget when any file matches. `--timeout` overrides both budgets.
  Clean head and base checks run all batches. Each mutant runs fast tests first
  and still runs slow tests if it survives. Interrupted hunk checks block delivery.
  When mutation is required, `--no-mutation` writes only `test-quality-preview.json`.
- Prefer named JUnit or Go results. Node spec failures are matched when the names
  are unique and account for the failure count. Two unparsed exit codes cannot
  establish that a failure already existed.

```toml
[governance]
verify_tests_timeout_seconds = 15
slow_test_globs = ["tests/browser/*", "packages/*/test/browser/*"]
slow_test_timeout_seconds = 180
```

### Decision stops and usage

For an explicit request to share verified partial work, preview
`fixctl publish GH-42 --draft-only --partial --dry-run` and then omit `--dry-run`.
Only unpublished code tickets stopped for architecture or product decisions qualify.
The GitHub adapter requires a single github.com origin matching the configured
repository for fetch and push. An open Draft on the same branch can be updated. The command records `draft.json`
and keeps the STOP. It never posts a tracker comment, marks DONE, closes or merges.
Normal publication still requires the complete workflow.

Export request deltas using the JSONL example above and run
`fixctl usage GH-42 < counters.jsonl`. Use opaque request IDs. Identical retries
are ignored. Conflicting IDs, foreign tickets, invalid counters and extra fields
are rejected before append. The scorecard reports cache hit rate and uncached
input plus output by role and step. These are two views of the same requests.

## Reproducing the offline comparison

Run `uv run python tests/bench_delivery.py` in a clone containing commit
`20886084fb64c11a61cf0d1eee6c457daa4d434f`. The runner loads the archived package and the
working tree in separate processes in seeded random order. Each uses the same local Git fixture,
scripted reviews and local forge. Four repeats cover each of six flows. The resume case deliberately
requests both mutation and verification twice. Revision includes a second commit and local publication.
The UI cases exercise the repro gate with structural fixtures. They do not open a browser.

For actual paired work, export each scorecard at first delivery or the chosen stop. Hold the issue,
repository snapshot, model, effort, cache conditions, machine and endpoint constant. Collect usage from
every role. Run `uv run python tests/compare_delivery.py pairs.jsonl` with one JSON object per distinct
ticket, containing the two scorecard objects under `base` and `candidate`. The output counts endpoint changes
separately and reports per-ticket candidate/base ratios for matched publications only. Missing counters
and zero denominators are excluded. Engineering seconds include waits. Keep independent expected
outcomes and 14-day same-cause rework labels separate from the CLI verdict. Report correct releases
and actual completion alongside missed defects.
