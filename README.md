# fixctl

[简体中文](README.zh-CN.md) · [Evidence contract](docs/TECH-DESIGN.md) · [Measurements](docs/DELIVERY-COMPARISON.zh-CN.md)

An agent investigates and fixes a bug. fixctl checks that the defect was reproduced, the same probe passed on the patch and an independent reviewer approved that evidence. A new commit invalidates delivery credit.

## Start

Use Python 3.12+, Git and Bash on macOS or Linux. GitHub delivery also needs an authenticated `gh` and an origin pointing to the same GitHub repository. Install from this checkout.

```sh
uv tool install .
cd /path/to/project
fixctl doctor
fixctl setup --runtime codex
```

Choose `codex`, `claude` or `antigravity` for project integration. Omit the runtime to use the CLI alone. Configure the [review channel](docs/TECH-DESIGN.md#independent-review) before opening a ticket. In a trusted project, invoke `/fixctl 468` or `$fixctl 468` through the installed skill.

| Command | Result |
| --- | --- |
| `fixctl setup` | Create missing configuration and ignore local artifacts. Add `--runtime NAME` for project integration. |
| `fixctl update` | Sync installed integrations in the current project. Preview with `--dry-run`. |
| `fixctl doctor` | Inspect the project, test commands, review channel, installed files and hooks. |
| `fixctl start 468` | Pin the GitHub issue and base, then create or resume an isolated worktree. |
| `fixctl next 468` | Read the current task and evidence paths as JSON. |
| `fixctl verify 468` | Measure the frozen probe, project tests and their inputs. Add `--review` to invoke a configured independent reviewer. |
| `fixctl publish 468` | With user authorization, create or update a Draft PR. Preview with `--dry-run`. |

Run these commands in the original checkout. Use a number, `GH-468` or the matching GitHub URL. Quote `'#468'` in a shell. For a local exercise use `fixctl start 468 --offline --title "Wrong total"`. Offline publication records a local result and never pushes.

## Maintaining a project

`init` remains an alias for `setup`. Repeating setup keeps existing configuration and local edits. Review the returned diagnostics and commit the project files your team shares.

Upgrade the CLI once using its original package manager. For a local `uv tool install .`, update the fixctl source checkout and run `uv tool install --force .` there. Then run `fixctl update --dry-run` and `fixctl update` in each configured project. These commands only use the installed templates. Files listed under `customized` need a manual merge, including unrecognized files from older installations.

## First verification

`doctor` checks Git, configured test directories, runtime files, hooks and review configuration. Use the project's documentation and CI to choose test commands. After inspecting the project, `doctor --run-setup` explicitly runs trusted setup in a disposable checkout of local HEAD.

For one new pytest or Node `node:test` regression, supply [native.json and a test file](docs/TECH-DESIGN.md#native-regression-tests) instead of a shell probe. Verify the expected failing assertion on base, then commit the exact test with the fix and verify again. Project tests remain mandatory.

The pytest probe defaults to `python3`. Set `python = ["uv", "run", "python"]` under `[verifier]` in `.fixctl.toml` to use a project runner. Each detached checkout needs access to the interpreter and dependencies.

Check `review_ready`, `blocker` and `next_action` before dispatching a reviewer. If `HOST_CAPABILITY_UNVERIFIED` appears, confirm that the host supplies named agent and completion events. In sealed mode use a named fixer from the first edit. Refresh on the same HEAD preserves its author receipt if both tickets require seals. Fresh evidence and review remain mandatory.

## Investigation and UI evidence

The Investigator explores the codebase and local environment freely and hands off **What, Where, Why and Proof**. The Fixer corrects the cause and adds regression tests. The Reviewer independently challenges all four answers, the patch and the evidence. Notes in `ac.json` are optional. If reproduction fails, report the experiments, observations and missing input.

Duplicate test commands in the same directory run once. Issue formatting and [limited documentation changes](docs/TECH-DESIGN.md#when-to-refresh) on the base branch can reuse existing proof. If those documents affect the build or runtime, integrate the new base and refresh first.

UI review includes paired captures for every UI AC. Use `fixctl publish 468 --screenshots --dry-run` to preview the pairs cleared for sharing. Only publish with `--screenshots` after explicit authorization and [uploader setup](docs/TECH-DESIGN.md#ui-comparisons). The default keeps images local.

## Focused retries

One independent reviewer reads requirements, challenges the full diff, then inspects the original evidence. A missing observation keeps the task at `review` with `needs_evidence`. Submit [a focused response](docs/TECH-DESIGN.md#focused-evidence-requests) with `fixctl verify 468 --supplement FILE`. The same commit can receive a new review against the updated digest. A confirmed rejection still requires a new commit.

| Goal | Command |
| --- | --- |
| Preview reuse and invalidation reasons | `fixctl next 468 --explain` |
| Wait for an active ticket | `fixctl next 468 --wait 300` returns `task=wait` if still busy |
| Resume with paths for one role | `fixctl next 468 --role fixer` (also `main`, `investigator`, `reviewer`) |
| Locate failures in the current verification attempt | `fixctl next 468 --failed` |

For [offline measurements](docs/TECH-DESIGN.md#local-views-and-measurements), run `python3 -m tools.ticket_report --repo /path/to/project 468` from the fixctl source checkout. Add `--timeline` for raw events.

Verification runs serially by default. Projects with independent services, data, ports and build outputs may enable [isolated checks](docs/TECH-DESIGN.md#isolated-checks) to retry individual jobs and overlap up to two checks.

## Upgrading

This release breaks the previous CLI and ticket format. See the [migration guide](docs/ADAPTIVE-DELIVERY.md) before using a previous configuration. Old approvals never satisfy a new ticket. The CLI never merges a PR.

The skill and tools assume a trusted local checkout, runtime and reviewer integration. Probes, setup and project tests run with the local user's permissions. Inspect them before execution. Git worktrees isolate changes to tracked files. Use a separate sandbox for untrusted code.
