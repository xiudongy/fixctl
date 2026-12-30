# Evidence contract

A ticket has `issue.json`, `evidence.json`, `review.json` and `artifacts/`. The controller locks the ticket and pins hashes and role receipts in the checkout's Git metadata directory. Keep that directory with the worktree. `next` recomputes its answer from Git and these records. It never creates an assignment.

| Observed condition, in order | Task |
| --- | --- |
| No valid base proof | `investigate` |
| No patch, or current review requested changes | `fix` |
| Current commit lacks valid fix observations and tests | `verify` |
| Approval missing for the exact commit and evidence digest | `review` |
| Approval and proof match | `publish` |
| Matching local receipt already recorded | `done` |

The final condition takes precedence over another publication. A dirty worktree, changed frozen probe or damaged controller file stops the command with a diagnostic. `done` records a historical delivery. It makes no claim about subsequent PR state or CI.

## Project maintenance

`setup [--runtime NAME]` creates a missing version 2 config and appends the local artifact ignore rule once. The optional project installation writes the bundled Skill, roles, command and host hooks. `init` is a compatibility alias. Setup and update both return static diagnostics.

`update` validates the project config and all installed integrations before writing. `update --dry-run` previews changes using the same local templates without modifying any files. Upgrade the CLI separately through the original installation method.

Each runtime stores a version and managed file digests in `skills/fixctl/.fixctl-install.json`. Sync restores missing files, updates files matching their previous digest and adds missing hook registrations. Divergent files without a matching digest are listed under `customized` for manual review. Sync leaves obsolete files alone. The top-level `integrations` plan describes the proposed changes. `diagnostics.integrations` describes the state at the end of the command.

## Preflight and recovery

`doctor [--runtime NAME]` works before setup. It reads Git metadata, configured test directories and review settings. It checks installed Skills, reviewer roles and Hook registrations. For Claude, both the reviewer role and agent profile must be present. Runtime files alone cannot prove that the host emits the required events. Choose test commands from the project's documentation and CI. The default branch check uses the local origin/HEAD ref when available.

`doctor --run-setup` is a separate opt-in for trusted repositories. It creates a temporary detached checkout of local HEAD, executes the configured worktree setup if present, requires a clean checkout on the same commit, then removes it. Setup receives FIXCTL_SIDE=base, FIXCTL_REPO_ROOT and a unique FIXCTL_RUN_ID. This preliminary check has no ticket directory, creates no ticket evidence and does not run tests. External effects of setup are the operator's responsibility.

The CLI emits JSON on stdout. Controller failures emit a JSON diagnostic on stderr with code, message and next_action and exit 1. Argument errors and interrupts retain their own exit codes. Hook transports retain their native refusal format. Common recovery cases follow.

| Code | Recovery |
| --- | --- |
| NO_TICKET, MISSING_PROBE, NO_PROJECT_TESTS | Initialize the ticket or complete its frozen inputs before RED |
| SETUP_FAILED, PROBE_EXIT, INVALID_OBSERVATION, TEST_FAILED, TIMEOUT | Use `next N --failed --explain` to locate the phase and original log before retrying |
| PYTEST_UNAVAILABLE | Inspect `verifier.python` and ensure pytest is installed in the detached checkout environment |
| CONFIG_CHANGED, ORACLE_CHANGED | Inspect and restore the input or refresh deliberately |
| MISSING_FIXER_RECEIPT, SELF_REVIEW | Let the identified fixer finish and use a different reviewer. If the host cannot provide completion events, report the missing prerequisite |
| NEEDS_EVIDENCE | Supply the requested observation on this revision |
| TICKET_BUSY | Wait with `next N --wait 300` and use its new state |

`review_ready` means the controller can accept a review on the current evidence, subject to the named host or external integration being available. It never grants approval. If the project has no local integration or named fixer receipt, `next` can report `HOST_CAPABILITY_UNVERIFIED` on the named host channel. Confirm global hooks and agent completion events before dispatch. A detected but incomplete local integration still blocks dispatch with `NO_REVIEWER` when no other configured channel is ready. Missing author receipts can be reported even before GREEN. Sealed review checks the author before a host Write and rechecks it at completion. A refresh with unchanged HEAD and seals required on both sides can retain the matching fixer identity. Pending writes and prior approvals never carry over.

## Investigation

An Investigator owns the four answers. The agent chooses how to get there, including reading callers and issue comments, setting up local services, testing hypotheses and reproducing on the pinned base. Use `artifacts/scratch/` for experiments. Put final inputs in `artifacts/repro/`. Keep the primary checkout and production code unchanged.

Hand off What, Where, Why and Proof using the source, probe and logs. The example includes optional notes in `investigation`. A measured failure earns RED and freezes the entire probe, including any notes. The reviewer must challenge the diagnosis and request changes if evidence for any answer is missing. If reproduction fails, report the experiments, observations and missing input. Resume investigation when the input is available.

## Native regression tests

Use this mode for one new, independent unit test with a stable name and assertion message. Create `artifacts/repro/native.json` and the file specified by `file` under that same directory. Omit ac.json and run.sh. For pytest use the following pair.

```json
{"runner":"pytest","file":"tests/test_total.py","test":"test_total","failure":"wrong sum"}
```

```python
from calc import add

def test_total():
    assert add(2, 3) == 5, "wrong sum"
```

For Node use a runtime with a streaming test reporter supporting structured assertion causes. For example, for a CommonJS module exporting add, use these files.

```json
{"runner":"node","file":"test/total.test.cjs","test":"adds","failure":"wrong sum"}
```

```js
const test = require('node:test');
const assert = require('node:assert/strict');
const { add } = require('../calc.cjs');
test('adds', () => assert.equal(add(2, 3), 5, 'wrong sum'));
```

The pytest adapter defaults to `["python3"]`. To select a launcher, configure its argument list in `.fixctl.toml` before starting a ticket.

```toml
[verifier]
python = ["uv", "run", "python"]
```

Other options include `["poetry", "run", "python"]` and `[".venv/bin/python"]`. fixctl appends `-c` and the adapter directly, without shell expansion. Relative paths resolve inside each detached checkout. If using a local virtual environment, create it there with `project.worktree_setup_cmd` and keep it ignored by Git. The runner needs pytest and the project dependencies on both revisions. Node uses `node` on PATH.

1. Keep the required project test command or tests.sh. Include the new test in the project's normal test layout. A Node `describe` suite may wrap the single case. Suite hook failures, skips and extra tests invalidate the result. Pytest retries must agree on the outcome and assertion, with successful setup and teardown for every attempt.
2. Before editing the patch, run `verify N`. After setup the controller injects the new file into the temporary base only. The relative path must be absent on base and cannot traverse links. One named case must fail with an assertion whose message contains the literal failure string. Missing, skipped, extra, setup-failing or wrong tests receive no credit. The file is removed from the temporary base before checking Git cleanliness.
3. Copy the test from repro to the same relative path in the ticket worktree, fix the cause and commit both. Run `verify N`. The committed file must match the frozen bytes. The same case must pass and all configured project checks must pass. The result maps to the defect AC-1. Inspect native.log, probe.log and ac.jsonl on both sides.
4. The reviewer confirms the assertion actually distinguishes the defect and that the project suite collects the committed regression. Running a file directly cannot prove normal suite discovery. For custom runners, edits to existing tests, additional criteria, UI or external effects, use the shell protocol below.

## Example probe

For a project with a faulty `calc.add` function, prepare these files in `.fixctl/468/artifacts/repro/`. This example assumes adding 2 and 3 gives a wrong result on base. Adapt it to the reported behavior and add guard criteria for invariants.

`ac.json`

```json
{
  "investigation": {
    "what": "With inputs 2 and 3 the function returns -1. The caller expects 5.",
    "where": "calc.py, add(a, b), return expression",
    "why": "The implementation subtracts the second operand. The zero case hides the error.",
    "proof": "AC-1 calls add(2, 3) on base and records actual=-1 in probe.log."
  },
  "items": [{"id":"AC-1","kind":"defect","level":"unit","description":"2 + 3 returns 5"}]
}
```

`run.sh`

```bash
set -eu
actual=$(python3 -c 'from calc import add; print(add(2, 3))') || exit 2
printf 'actual=%s\n' "$actual"
if [ "$actual" = 5 ]; then
    echo '{"ac":"AC-1","status":"pass","level":"unit"}' >> "$FIXCTL_AC_LOG"
    exit 0
fi
echo '{"ac":"AC-1","status":"fail","level":"unit"}' >> "$FIXCTL_AC_LOG"
exit 1
```

Supply `tests.sh` with the project regression command, for example `python3 -m pytest -q`, or configure `test_command` in the top level of `.fixctl.toml` before starting. By default, each distinct (directory, command) pair runs once in first-seen order. All suites must succeed.

1. Run `fixctl verify 468` while the ticket worktree still points at base. A measured failure freezes the probe. Defects require fail on base and pass on the patch. Guards require pass on both. Exit 1 represents a reproduced defect, 0 represents success and other exits block credit. A missing, duplicate, unexpected or skipped observation blocks credit.
2. Commit the patch and regression tests in the returned worktree. Run `fixctl verify 468` again. Each side runs in a fresh detached checkout. Use `$FIXCTL_REPRO` for frozen helper files. Review logs in `artifacts/<run>/`. Matching base results are reusable. Force a fresh run after an external environment change with `--rerun`, or change `verifier.environment_id` and refresh. An unsuccessful rerun invalidates prior proof.
3. Obtain independent review and inspect `fixctl publish 468 --dry-run`. Only authorized publication may create or update a Draft PR. The CLI pushes the exact reviewed SHA and refuses unrelated drafts and ready PRs.

For `ui` and `e2e` observations supply `scenario`, the expected `role` on the AC, and a `ui` object with `mode=live`, `side` matching `$FIXCTL_SIDE`, `role`, `action`, `page` without query or fragment, `outcome` and a PNG `capture` filename under `$FIXCTL_CAPTURE_DIR`. A submission also requires `network=true` and `persisted=true`. Named AC controls require a matching true entry in each observation. The reviewer checks that the assertions and captures actually represent the reported behavior.

## Isolated checks

The default runs patch tests after the probe in one disposable checkout. A failure discards credit for that side. If each check can start from a fresh checkout and run independently, configure this before opening the ticket.

```toml
[verifier]
isolated_checks = true
environment_id = "toolchain-v3-fixture-v2"
workers = 2
```

The base still runs first. The fix probe and each distinct test command get separate detached worktrees, setup runs, logs and `FIXCTL_RUN_ID` values. Use the ID to namespace mutable fixtures. One worker is the default, two allow overlap. Account for repeated setup costs. Keep the default shared checkout for order-dependent suites or shared external state.

After a failure, inspect `fixctl next 468 --failed`, resolve the problem and retry `fixctl verify 468`. Successful jobs in `partial` cannot authorize review. Reuse requires matching commit, ticket, frozen probe, config and intact job directory digests. The final `fix.tests` array follows command order. Inspect each referenced run as well as the probe. A changed log invalidates the proof and requires review again. Use `verify --rerun` to discard all reuse. The operator maintains the environment ID, including images, dependencies and fixtures. Update it and refresh when those inputs change.

The controller determines the test list once from the pinned configuration and the file names included in the probe digest. Each isolated test must execute its assigned command and retain its indexed log. On upgrade, run `verify` again for isolated receipts without `test_count`. The controller rechecks the command count and individual logs, reruns missing checks and requires review of the updated digest.

The first failure or Ctrl-C cancels queued checks and stops active check process groups. `next --failed` reports the failing jobs and omits cancelled siblings. On Ctrl-C the CLI exits with status 130 after worker cleanup. Retry with `verify` after inspecting any external fixtures. An interrupted job earns no credit. Independent jobs already checkpointed under partial can be reused after input checks. A completed partial set still requires successful final collection before GREEN.

`next N --explain` previews the normal verification plan. Reuse requires a current receipt. Reasons include no_receipt, commit_changed, artifact_invalid and base_required. A forced rerun discards all reuse. The shared checkout is one fix_and_tests job. Independent mode lists one fix probe and one job per command. Never combine approvals across revisions.

Verification runs in the foreground or under the host's background facility. The exclusive ticket lock prevents duplicate verification. During a run `next N` can return task=wait with the last reported phase and attempt ID. With `--wait SECONDS` it waits to acquire the lock, then recomputes the state. A timeout returns task=wait without cancelling the active run. A progress snapshot can be stale and cannot authorize a transition. Resume after interruption with next and verify. No background daemon or remote queue is required.

## When to refresh

Preview and publication both compare the current Issue with the pinned copy. Title padding, CRLF vs LF and outer empty lines in the body are ignored. Changes to the number, URL, wording or body indentation require inspection.

An advanced base can reuse proof only on a fast-forward with an identical tree or changes limited to new or edited regular, non-executable `README.md` at the root and `.md` files under `docs/`. Changes to `AGENTS.md` and overlap with the patch block reuse. The preview and draft identify the advanced tip separately from the tested commits. If the project uses these documents as executable or build inputs, integrate the new base and refresh before publishing. No merged tree is tested automatically.

If the base moves again during delivery, retry publication. For substantive changes, inspect the Issue, integrate any new base into the ticket branch and use `start 468 --refresh` to collect new proof and review.

## Independent review

Choose one integration before starting.

- A host providing named tool and completion events can use `fixctl-fixer` and `fixctl-reviewer` with distinct agent IDs. The reviewer uses a single Write of the exact JSON to `artifacts/verdict.json`. The hook compares the write digest at completion. Set `[governance] require_seals = true` or `FIXCTL_AGENT_SEALS=1` before starting to mandate both host receipts. Hosts without matching events cannot meet this setting.
- For a host without named events, a trusted operator can configure a separate reviewer executable using `git config --local fixctl.reviewer /absolute/path/to/reviewer`. Use a trusted installation outside the patch. The command is split into arguments and receives a JSON request on stdin with the paths, instructions, head and evidence digest. Run `fixctl verify 468 --review`. The subprocess must return one JSON object on stdout. Without a configured channel the controller stops at review.

```json
{"head":"<full SHA>","evidence":"<digest from next>","summary":"<what was checked>","verdict":"approve","findings":[]}
```

Use `changes_requested` with nonempty findings for any counterexample. A new commit requires fresh checks and review. Do not edit the controller's review record. The local host, reviewer implementation and project configuration are trusted. A local file hash detects drift. It cannot authenticate a malicious process with the same OS privileges.

## Focused evidence requests

Keep one independent reviewer through requirements, code and evidence. Record a protected behavior and counterexample before reading the patch. A reviewer who needs a specific additional observation can return the following object through the existing review channel. Use actual values from `next`.

```json
{"head":"<full SHA>","evidence":"<digest>","request":"needs_evidence","summary":"Check add(3,2) on this HEAD to exclude a one-sided special case."}
```

This keeps `task=review` with an empty verdict. Main gathers the focused observation at that revision, keeping untrusted material local. Prepare a private JSON file of at most 16 KiB outside the worktree and frozen probe. Include the check, result and any limits. If the check is unavailable, describe the gap honestly.

```json
{"head":"<full SHA>","evidence":"<digest>","observation":"Called add(3,2) in a clean checkout of the requested commit and got 5."}
```

Run `fixctl verify 468 --supplement /path/to/answer.json`. The controller snapshots the response in `evidence.json`, changes its digest and requires a fresh verdict. Return to the reviewer with the new digest, or add `--review` to invoke the external process immediately. If that process fails after submission, retry `verify 468 --review` alone. Supplementary text cannot satisfy required ACs, change the probe or replace measured tests and captures. The independent reviewer checks the source and rejects unresolved material gaps. Confirmed rejections still require a new commit. Rebuilding the proof discards supplements.

An outstanding question follows its commit across both `verify --rerun` and `start --refresh`. After refreshing the same HEAD, collect fresh proof, then answer using the new evidence digest. Refresh discards earlier answers and approvals. A different HEAD gets its own verification and review.

## Local views and measurements

`next 468 --role main|investigator|fixer|reviewer` provides paths for one role. The reviewer starts with requirements alone. During evidence review use plain `next 468` to obtain the current digest and comparison pairs. `next 468 --failed` locates failed jobs in the latest recorded verification for the current ticket run and HEAD. Input failures report a phase and error code even when no job started. The view omits log contents. Use the original logs and CLI error to diagnose a failure.

Run the offline report from a fixctl source checkout with Python 3.12+. Pass the original project root and ticket number. The script reads the private Git ticket directory's `events.jsonl` and optional usage export. It works even when the ticket worktree is dirty or gone. It neither invokes verification nor grants delivery credit.

```sh
python3 -m tools.ticket_report --repo /path/to/project 468
python3 -m tools.ticket_report --repo /path/to/project 468 --timeline
```

The JSON report includes event counts, verification errors and total verification wall time, first RED, GREEN, review and approval timestamps, and time from start to first publication including pauses. Offline publication counts as local delivery. RED and GREEN are recorded when evidence is pinned, so a subsequent failure cannot hide a completed stage. The event log is best effort. Older logs may lack timestamps. The optional timeline includes raw events in recorded order. New records retain failed job details for recovery and omit per-phase timings and full plans.

A host can append one JSON object per request to `.fixctl/468/usage.jsonl`. Use a unique request ID and input inclusive of cached tokens. Cached input and cost in millionths of a US dollar are optional.

```json
{"ticket":"468","id":"req-1","input":2300,"cached":1800,"output":180,"cost_microusd":4200}
```

Usage covers the exported requests only, including revisions if exported. Duplicate IDs count once. Check skipped rows for malformed, conflicting or foreign records. Missing cache or spend data stays unknown. For paired trials, save the report JSON at first delivery on both sides and use `tests/compare_delivery.py` with one JSONL record per matched ticket containing `base` and `candidate`. Keep the host, model, effort and cache conditions comparable. Separately track missed defects, unsupported blocks and QA returns over equal observation windows.

## UI comparisons

The reviewer opens both captured PNGs for each AC listed in `comparisons`. Paths are relative to the ticket directory. Check scenario, role, viewport, fixture, action and outcome. Request changes if the evidence cannot be inspected or does not establish the claim. For a performance issue, inspect comparable measurements as well. When approving UI evidence, include a `visuals` object with a decision for every pair.

```json
{"head":"<SHA>","evidence":"<digest>","verdict":"approve","findings":[],"summary":"Compared the same cart before and after.","visuals":{"AC-1":"share","AC-2":"private"}}
```

Use `private` unless both captures are suitable for public viewing. Check the pixels for personal data, account details, secrets and private documents. No OCR is performed. Redact at capture time, rerun and obtain fresh review if needed. Publication refuses unexpected PNG chunks, broken checksums, trailing data, private duplicates and mismatched hashes. Limits are 10 MiB per PNG and 32 MiB per set of unique images.

Before `start`, an operator may register a trusted uploader outside the patch. The controller pins the local Git command, splits it into arguments without a shell, appends a content-addressed filename (`<sha256>.png`), and sends only that PNG on stdin. Return one permanent HTTPS image URL on stdout, without credentials, query or fragment. Use an approved image host that serves the uploaded bytes to PR readers. For example, a wrapper for an existing endpoint accepting authenticated PUT requests can use the following shape. Configure access on the host, outside the project.

```sh
#!/bin/sh
set -eu
url="https://images.example.org/fixctl/$1"
curl --fail --silent --show-error --output /dev/null --upload-file - --header 'Content-Type: image/png' "$url"
printf '%s\n' "$url"
```

```sh
git config --local fixctl.imageUploader /absolute/path/to/approved-uploader
fixctl start 468
# After verification and review, preview without uploading.
fixctl publish 468 --screenshots --dry-run
# Only with explicit permission to share the images.
fixctl publish 468 --screenshots
```

The dry run uses local paths. Plain publication sends no screenshots. The flag uploads only pairs marked `share` and embeds them as Before and After columns. It can also add images to the same open draft after text-only publication. Offline tickets support preview only. No images enter Git. If a later upload or forge call fails, previously uploaded objects can remain on the image host. Use idempotent storage and the host's retention policy. A changed image, probe, patch or configuration requires new evidence or review.

## Verification and recovery tests

Run `uv run pytest`, `uv run ruff check fixctl tests` and `uv run pyright`. For the frozen legacy suite, use a separate directory and the exact commit used by the benchmark. Fetch PR #7's head if the checkout lacks that object.

```bash
reference=$(mktemp -d)
git archive 284c7045ace32c5cfc60e124cb618e4952ebdbb3 | tar -x -C "$reference"
(cd "$reference" && uv run pytest)
uv run python tests/bench.py 6
uv run python tests/replay.py /path/to/.fixctl/tickets/GH-468
```

The legacy replay checks stored observations only. It cannot grant approval. The benchmark uses scripted reviewers, Git repositories and local publication in temporary directories.
