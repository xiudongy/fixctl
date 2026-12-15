# fixctl

[简体中文](README.zh-CN.md) · [Evidence contract](docs/TECH-DESIGN.md) · [Measurements](docs/DELIVERY-COMPARISON.zh-CN.md)

An agent investigates and fixes a bug. fixctl checks that the defect was reproduced, the same probe passed on the patch and an independent reviewer approved that evidence. A new commit invalidates delivery credit.

## Start

Use Python 3.12+, Git and Bash on macOS or Linux. GitHub delivery also needs an authenticated `gh` and an origin pointing to the same GitHub repository. Install from this checkout.

```sh
uv tool install .
cd /path/to/project
fixctl init --runtime codex
```

Choose `codex`, `claude` or `antigravity` for project integration. Omit the runtime to use the CLI alone. Configure the [review channel](docs/TECH-DESIGN.md#independent-review) before opening a ticket. In a trusted project, invoke `/fixctl 468` or `$fixctl 468` through the installed skill.

| Command | Result |
| --- | --- |
| `fixctl init` | Create minimal configuration and ignore local artifacts. |
| `fixctl start 468` | Pin the GitHub issue and base, then create or resume an isolated worktree. |
| `fixctl next 468` | Read the current task and evidence paths as JSON. |
| `fixctl verify 468` | Measure the frozen probe, project tests and their inputs. Add `--review` to invoke a configured independent reviewer. |
| `fixctl publish 468` | With user authorization, create or update a Draft PR. Preview with `--dry-run`. |

Run these commands in the original checkout. Use a number, `GH-468` or the matching GitHub URL. Quote `'#468'` in a shell. For a local exercise use `fixctl start 468 --offline --title "Wrong total"`. Offline publication records a local result and never pushes.

## Investigation and UI evidence

The Investigator explores the codebase and local environment freely and hands off **What, Where, Why and Proof**. The Fixer corrects the cause and adds regression tests. The Reviewer independently challenges all four answers, the patch and the evidence. Notes in `ac.json` are optional. If reproduction fails, report the experiments, observations and missing input.

Duplicate test commands in the same directory run once. Issue formatting and [limited documentation changes](docs/TECH-DESIGN.md#when-to-refresh) on the base branch can reuse existing proof. If those documents affect the build or runtime, integrate the new base and refresh first.

UI review includes paired captures for every UI AC. Use `fixctl publish 468 --screenshots --dry-run` to preview the pairs cleared for sharing. Only publish with `--screenshots` after explicit authorization and [uploader setup](docs/TECH-DESIGN.md#ui-comparisons). The default keeps images local.

## Upgrading

This release breaks the previous CLI and ticket format. See the [migration guide](docs/ADAPTIVE-DELIVERY.md) before using a previous configuration. Old approvals never satisfy a new ticket. The CLI never merges a PR.

The skill and tools assume a trusted local checkout, runtime and reviewer integration. Probes, setup and project tests run with the local user's permissions. Inspect them before execution. Git worktrees isolate changes to tracked files. Use a separate sandbox for untrusted code.
