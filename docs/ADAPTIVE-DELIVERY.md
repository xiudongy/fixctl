# Migration from PR #7

Finish existing tickets with their matching CLI and skill, or open a new ticket and produce fresh proof. The old `.fixctl/tickets/GH-468` is retained. The new ticket uses `.fixctl/468` with a different branch and worktree. Do not copy approvals across versions.

| Previous operation | New operation |
| --- | --- |
| `setup` / `init` | `setup --runtime claude`, `codex` or `antigravity` from the project. Reinstall the matching skill. Review existing host settings and remove obsolete agent profiles manually. |
| `intake` | `start 468` or `start 468 --offline --title "…"` |
| `status` / `summary` / `resume` | `next 468` reads the current evidence. The response from each successful command includes the next task. |
| `done`, `risk`, `related`, `verify-tests` | The agent chooses changes and regression coverage. Supply the actual project test command and run `verify 468`. |
| `revise` | Address all findings in the same ticket worktree. Commit, verify and obtain independent review again. |
| `publish` | Explicit Draft PR or local receipt. Review-only partial drafts, issue comments, classification, closing without code and automatic merges are outside this CLI. |

## Upgrading from the first five-command release

Reinstall the CLI and run `fixctl setup --runtime <runtime>`. Inspect and retire obsolete Reproducer profiles manually. Merge files listed under `customized` before using the new workflow. Route the initial task `investigate` to `fixctl-investigator`. Keep the existing `artifacts/repro/` location. Use the probe and logs to support [the four answers](TECH-DESIGN.md#investigation). Notes in `ac.json` are optional. For existing frozen records, finish with the original version or use `start --refresh` before changing the probe. Legacy approvals do not authorize sharing images.

External reviewers must inspect the new `comparisons` entries and supply `visuals` for UI approvals. No new fields are needed for text-only review. Set up the optional image uploader before opening the ticket.

## Upgrading from d508086

Update the CLI and installed skills together. Existing final review responses remain valid. To request a [focused observation](TECH-DESIGN.md#focused-evidence-requests), update the external reviewer to handle the request and inspect the supplemental evidence. Configure [isolated checks](TECH-DESIGN.md#isolated-checks) only for independent suites. The previous `isolated` setting does not opt in. For rollback, finish new tickets with this version or collect fresh proof in a separate checkout with the previous CLI. Older versions cannot validate individual test receipts or pending requests.

## Upgrading from 671bc8d

Keep the existing shell probe and project commands for open tickets. Native regression tests are optional for new work. Install the new CLI once using your original install method. Run `fixctl doctor` and `fixctl update --dry-run` in each checkout, then `fixctl update`. Reconcile customized templates manually. Use `fixctl setup --runtime NAME` to add a new integration. Scripts using `fixctl init` still work. Only use `fixctl doctor --run-setup` after inspecting the configured command.

Consumers should use the exit code and parse JSON diagnostics on controller failures. A busy `next` now returns task=wait. Wait for the lock and re-read before dispatching work. For scripts that used `next --perf` or `next --timeline`, run `python3 -m tools.ticket_report --repo /path/to/project 468` from the fixctl source checkout. Add `--timeline` for events. The report JSON now appears directly on stdout. The controller remains the authority for approvals. Newer isolated retries can save completed jobs before an interruption. Unfinished jobs must run again. Stay on this version to finish tickets using native.json.

## Configuration

Use `version = 2` in new projects. Existing version 1 files can supply `project.default_branch`, `project.worktree_setup_cmd`, `verifier.timeout_seconds`, `packages[].path` and `test_cmd`, `privacy.secret_env_files` and `extra_patterns`, `governance.require_seals`, GitHub repo and account checks and `tracker.close_issue_on_merge`. Each configured test command runs on the patch in its package directory. Replace old placeholders with executable commands. Use `test_command` at the top level for a single suite. Any config edit invalidates the ticket.

Local-only projects must explicitly choose `--offline`. Native ephemeral orchestration and auto-merge settings must be removed before starting. Put service setup and teardown with a cleanup trap in the probe. The verifier runs base and fix serially. Remote CI and human merge decisions remain with the forge. There is no built-in mutation engine, dependency selection, cost routing, cross-ticket memory, agent lease CLI or waiver path.

## Recovery

Inspect the issue and configuration before `start 468 --refresh`. For an offline ticket add `--offline`. For a [base change that invalidates proof](TECH-DESIGN.md#when-to-refresh), first fetch and integrate the updated base into the ticket branch without overwriting shared history. Refresh archives previous receipts under `artifacts/previous-*`. The new run must earn RED, GREEN and review again. An unresolved rejection requires a new commit.

Restore the previous CLI and skill from [284c704](https://github.com/xiudongy/fixctl/tree/284c7045ace32c5cfc60e124cb618e4952ebdbb3) to roll back. Keep the new ticket files separate. Prior documentation is available in that tree.
