# Evidence contract

A ticket has `issue.json`, `evidence.json`, `review.json` and `artifacts/`. The controller locks the ticket and pins hashes and role receipts in the checkout's Git metadata directory. Keep that directory with the worktree. `next` recomputes its answer from Git and these records. It never creates an assignment.

| Observed condition, in order | Task |
| --- | --- |
| No valid base proof | `reproduce` |
| No patch, or current review requested changes | `fix` |
| Current commit lacks valid fix observations and tests | `verify` |
| Approval missing for the exact commit and evidence digest | `review` |
| Approval and proof match | `publish` |
| Matching local receipt already recorded | `done` |

The final condition takes precedence over another publication. A dirty worktree, changed frozen probe or damaged controller file stops the command with a diagnostic. `done` records a historical delivery. It makes no claim about subsequent PR state or CI.

## Example probe

For a project with a faulty `calc.add` function, prepare these files in `.fixctl/468/artifacts/repro/`. This example assumes adding 2 and 3 gives a wrong result on base. Adapt it to the reported behavior and add guard criteria for invariants.

`ac.json`

```json
{"items":[{"id":"AC-1","kind":"defect","level":"unit","description":"2 + 3 returns 5"}]}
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

Supply `tests.sh` with the project regression command, for example `python3 -m pytest -q`, or configure `test_command` in the top level of `.fixctl.toml` before starting. All configured suites must succeed.

1. Run `fixctl verify 468` while the ticket worktree still points at base. A measured failure freezes the probe. Defects require fail on base and pass on the patch. Guards require pass on both. Exit 1 represents a reproduced defect, 0 represents success and other exits block credit. A missing, duplicate, unexpected or skipped observation blocks credit.
2. Commit the patch and regression tests in the returned worktree. Run `fixctl verify 468` again. Each side runs in a fresh detached checkout. Use `$FIXCTL_REPRO` for frozen helper files. Review logs in `artifacts/<run>/`. Matching base results are reusable. Force a fresh run after an external environment change with `--rerun`, or change `verifier.environment_id` and refresh. An unsuccessful rerun invalidates prior proof.
3. Obtain independent review and inspect `fixctl publish 468 --dry-run`. Only authorized publication may create or update a Draft PR. The CLI pushes the exact reviewed SHA and refuses drift, unrelated drafts and ready PRs.

For `ui` and `e2e` observations supply `scenario`, the expected `role` on the AC, and a `ui` object with `mode=live`, `side` matching `$FIXCTL_SIDE`, `role`, `action`, `page` without query or fragment, `outcome` and a PNG `capture` filename under `$FIXCTL_CAPTURE_DIR`. A submission also requires `network=true` and `persisted=true`. Named AC controls require a matching true entry in each observation. The reviewer checks that the assertions and captures actually represent the reported behavior.

## Independent review

Choose one integration before starting.

- A host providing named tool and completion events can use `fixctl-fixer` and `fixctl-reviewer` with distinct agent IDs. The reviewer uses a single Write of the exact JSON to `artifacts/verdict.json`. The hook compares the write digest at completion. Set `[governance] require_seals = true` or `FIXCTL_AGENT_SEALS=1` before starting to mandate both host receipts. Hosts without matching events cannot meet this setting.
- For a host without named events, a trusted operator can configure a separate reviewer executable using `git config --local fixctl.reviewer /absolute/path/to/reviewer`. Use a trusted installation outside the patch. The command is split into arguments and receives a JSON request on stdin with the paths, instructions, head and evidence digest. Run `fixctl verify 468 --review`. The subprocess must return one JSON object on stdout. Without a configured channel the controller stops at review.

```json
{"head":"<full SHA>","evidence":"<digest from next>","summary":"<what was checked>","verdict":"approve","findings":[]}
```

Use `changes_requested` with nonempty findings for any counterexample. A new commit requires fresh checks and review. Do not edit the controller's review record. The local host, reviewer implementation and project configuration are trusted. A local file hash detects drift. It cannot authenticate a malicious process with the same OS privileges.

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
