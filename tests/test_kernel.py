import json
from itertools import product

import pytest
from workload import cli, fix, fixture, revision

from fixctl.cli import build_parser, main
from fixctl.decision import Observation, decide, observe, submit_review
from fixctl.runtime import handle_hook_event, install
from fixctl.store import git, read, write


@pytest.fixture
def ticket(tmp_path):
    return fixture(tmp_path)


@pytest.fixture
def fixed(ticket):
    cli(ticket, "verify")
    fix(ticket)
    cli(ticket, "verify")
    return ticket


def test_seven_commands_and_init_alias():
    parser = build_parser()
    commands = next(a.choices for a in parser._actions if a.choices)
    assert isinstance(commands, dict)
    assert commands["init"] is commands["setup"]
    assert set(commands) == {
        "setup",
        "doctor",
        "update",
        "init",
        "start",
        "next",
        "verify",
        "publish",
    }


def test_no_unsafe_decision():
    for flags in product((False, True), repeat=4):
        for verdict in ("approve", "changes_requested", ""):
            red, changed, green, sent = flags
            action = decide(Observation("commit", red, changed, green, verdict, sent))
            assert (action in ("done", "publish")) == (red and changed and green and verdict == "approve")


def test_end_to_end_restart_reuse_and_revision(ticket):
    t = ticket
    assert observe(t)["task"] == "investigate"
    cli(t, "publish", ok=False)
    cli(t, "verify")
    base = t.load("evidence")["base"]
    assert observe(t)["task"] == "fix"
    cli(t, "start", "--offline")
    assert t.load("evidence")["base"] == base
    assert (t.root / "calc.py").read_text() == (t.wt / "calc.py").read_text()
    fix(t)
    assert observe(t)["task"] == "verify"
    cli(t, "verify")
    assert observe(t)["task"] == "review"
    cli(t, "publish", ok=False)
    cli(t, "verify", "--review")
    assert observe(t)["task"] == "publish"
    cli(t, "publish", "--dry-run")
    assert not (t.artifacts / "published.json").exists()
    cli(t, "publish")
    assert observe(t)["task"] == "done"
    receipt = read(t.artifacts / "published.json")
    assert not receipt["url"]
    cli(t, "publish")
    assert read(t.artifacts / "published.json") == receipt
    revision(t)
    assert observe(t)["task"] == "verify"
    cli(t, "publish", ok=False)
    cli(t, "verify")
    assert observe(t)["task"] == "review"
    assert t.load("evidence")["base"] == base
    cli(t, "verify", "--review")
    cli(t, "publish")
    assert read(t.artifacts / "published.json")["head"] != receipt["head"]
    assert git(t.root, "status", "--porcelain") == ""
    assert git(t.root, "worktree", "list", "--porcelain").count("worktree ") == 2


def test_next_read_only(ticket):
    t = ticket
    before = {p: p.stat().st_mtime_ns for p in t.path.rglob("*")}
    cli(t, "next")
    assert {p: p.stat().st_mtime_ns for p in t.path.rglob("*")} == before


@pytest.mark.parametrize(
    "target",
    ["base", "fix", "tests", "probe", "ac", "config", "head", "dirty", "review", "issue", "evidence"],
)
def test_publish_rechecks_every_input(fixed, target):
    t = fixed
    cli(t, "verify", "--review")
    assert observe(t)["task"] == "publish"
    e = t.load("evidence")
    paths = {
        "probe": t.artifacts / "repro/run.sh",
        "ac": t.artifacts / "repro/ac.json",
        "base": t.artifacts / e["base"]["run"] / "probe.log",
        "fix": t.artifacts / e["fix"]["run"] / "ac.jsonl",
        "tests": t.artifacts / e["fix"]["run"] / "tests-0.log",
        "config": t.root / ".fixctl.toml",
        "dirty": t.wt / "scratch",
    }
    if target == "head":
        revision(t)
    else:
        with paths.get(target, t.path / f"{target}.json").open("a") as file:
            file.write("\n")
    cli(t, "publish", ok=False)
    assert not (t.artifacts / "published.json").exists()


def response(t, **extra):
    args = observe(t)
    return dict(
        dict(
            head=args["head"],
            evidence=args["evidence"],
            verdict="approve",
            findings=[],
            summary="tests and proof checked",
        ),
        **extra,
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"head": "wrong"},
        {"evidence": "wrong"},
        {"findings": [{"ac": "AC-1"}]},
        {"verdict": "changes_requested"},
        {"summary": ""},
    ],
)
def test_stale_or_inconsistent_reviews(fixed, bad):
    with pytest.raises(ValueError):
        submit_review(fixed, response(fixed, **bad), "host:review")
    cli(fixed, "publish", ok=False)


def test_rejection_requires_new_head(fixed):
    t = fixed
    submit_review(t, response(t, verdict="changes_requested", findings=["fails at 0"]), "host:review")
    assert observe(t)["task"] == "fix"
    cli(t, "verify", "--rerun")
    assert observe(t)["task"] == "fix"
    cli(t, "verify", "--review", ok=False)
    revision(t)
    cli(t, "verify", "--review")
    assert observe(t)["task"] == "publish"


def test_unsealed_file_cannot_authorize_publish(fixed):
    write(fixed.path / "review.json", response(fixed))
    cli(fixed, "publish", ok=False)


def test_tagged_review_and_author_separation(fixed):
    t = fixed
    write(t.private / "fixer", dict(actor="host:author", head=t.head))
    path = t.artifacts / "verdict.json"
    content = json.dumps(response(t))

    def event(actor, name):
        return handle_hook_event(
            {
                "hook_event_name": name,
                "agent_type": "fixctl-reviewer",
                "agent_id": actor,
                "tool_name": "Write",
                "tool_input": {"file_path": str(path), "content": content},
            },
            t.root,
        )[0]

    assert event("author", "PreToolUse") == 0
    path.write_text(content)
    assert event("author", "SubagentStop") == 2
    assert event("reviewer", "PreToolUse") == 0
    path.write_text(content + " ")
    assert event("reviewer", "SubagentStop") == 2
    path.write_text(content)
    assert event("reviewer", "SubagentStop") == 0
    assert observe(t)["task"] == "publish"


def test_workspace_and_lock(ticket, tmp_path):
    t = ticket
    with t.locked():
        cli(t, "verify", ok=False)
    assert not (t.path / "evidence.json").exists()
    assert main(["--repo", str(t.root), "start", "../outside", "--offline", "--title", "bad"]) == 1
    (t.artifacts / "repro/alias").symlink_to(tmp_path / "calc.py")
    cli(t, "verify", ok=False)
    assert not (t.path / "evidence.json").exists()


@pytest.mark.parametrize("runtime", ["claude", "codex", "antigravity"])
def test_runtime(tmp_path, runtime):
    install(tmp_path, runtime)
    first = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    install(tmp_path, runtime)
    assert first == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert {"investigator", "fixer", "reviewer"} == {p.stem for p in first if p.parent.name == "roles"}


def test_host_seals_and_worktree_gate(tmp_path):
    t = fixture(tmp_path, "[governance]\nrequire_seals=true\n")

    def event(role, agent, tool="", **args):
        name = "PreToolUse" if tool else "SubagentStop"
        return handle_hook_event(
            dict(
                hook_event_name=name,
                tool_name=tool,
                tool_input=args,
                agent_type=role,
                agent_id=agent,
                cwd=str(t.wt),
            ),
            t.root,
        )[0]

    assert event("fixctl-fixer", "f", "Edit", file_path="calc.py") == 2
    cli(t, "verify")
    assert event("fixctl-reviewer", "r", "Edit", file_path="calc.py") == 2
    assert event("fixctl-fixer", "f", "Edit", file_path="calc.py") == 0
    assert event("fixctl-fixer", "f", "Write", file_path=str(t.artifacts / "repro/run.sh")) == 2
    fix(t)
    assert event("fixctl-fixer", "f") == 0
    cli(t, "verify", "--review", ok=False)
    assert observe(t)["task"] == "review"
    verdict = t.artifacts / "verdict.json"
    body = json.dumps(response(t))
    assert event("fixctl-reviewer", "r", "Write", file_path=str(verdict), content=body) == 0
    verdict.write_text(body)
    assert event("fixctl-reviewer", "r") == 0
    assert observe(t)["task"] == "publish"
    (t.private / "fixer").unlink()
    cli(t, "publish", ok=False)


def test_foreign_repo_and_missing_tickets(ticket):
    t = ticket
    for action in ["next", "verify", "publish"]:
        assert main(["--repo", str(t.root), action, "https://github.com/other/project/issues/468"]) == 1
    assert main(["--repo", str(t.root), "next", "555"]) == 1
    assert not (t.private.parent / "555").exists()


def test_role_and_host_artifacts(tmp_path):
    for name in ["issue", "evidence", "review"]:
        path = tmp_path / ".fixctl/468" / (name + ".json")
        assert (
            handle_hook_event(
                {
                    "hookEventName": "PreToolUse",
                    "toolCall": {"name": "write_file", "args": {"TargetFile": str(path)}},
                },
                tmp_path,
            )[0]
            == 2
        )
        assert (
            handle_hook_event(
                {
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Bash",
                    "tool_input": {"command": f"echo invalid > {path}"},
                },
                tmp_path,
            )[0]
            == 2
        )
    file = tmp_path / ".codex/hooks.json"
    file.parent.mkdir()
    file.write_text("{")
    with pytest.raises(ValueError):
        install(tmp_path, "codex")
    assert file.read_text() == "{"


def test_configuration_changed_after_start(ticket):
    t = ticket
    (t.root / ".fixctl.toml").write_text("version = 2\n[verifier]\nenvironment_id='other'\n")
    cli(t, "verify", ok=False)
    assert not (t.path / "evidence.json").exists()
    cli(t, "start", "--offline", "--refresh")
    cli(t, "verify")
    assert observe(t)["task"] == "fix"


def test_role_boundaries_and_ticket_numbers(ticket):
    t = ticket

    def guard(role, tool, **args):
        return handle_hook_event(
            {
                "agent_id": "one",
                "agent_type": role,
                "hook_event_name": "PreToolUse",
                "tool_name": tool,
                "tool_input": args,
            },
            t.root,
        )[0]

    assert guard("fixctl-fixer", "Edit", file_path=str(t.root / "calc.py")) == 2
    assert guard("fixctl-fixer", "Write", file_path=str(t.artifacts / "repro/run.sh")) == 2
    assert guard("fixctl-investigator", "Write", file_path=str(t.artifacts / "repro/run.sh")) == 0
    assert guard("fixctl-investigator", "Write", file_path=str(t.artifacts / "scratch/check.py")) == 0
    assert guard("fixctl-fixer", "Bash", command="git -C .fixctl/worktrees/4680 commit -m test") == 0
    assert guard("fixctl-fixer", "Bash", command="git -C .fixctl/worktrees/468 commit -m test") == 2
    cli(t, "verify")
    assert guard("fixctl-investigator", "Edit", file_path=str(t.wt / "calc.py")) == 2
    assert guard("fixctl-investigator", "Edit", file_path=str(t.artifacts / "repro/ac.json")) == 2


def test_review_is_idempotent(fixed):
    cli(fixed, "verify", "--review")
    before = fixed.load("review")
    cli(fixed, "verify", "--review")
    assert before == fixed.load("review")
