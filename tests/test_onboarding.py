"""First-run inspection, evidence planning and recovery through public interfaces."""

import json

import pytest
from workload import cli, fix, fixture, revision

from fixctl.decision import observe, submit_review
from fixctl.runtime import handle_hook_event
from fixctl.store import git, read, write


def event(t, role, agent, tool="", **fields):
    return handle_hook_event(
        dict(
            agent_id=agent,
            agent_type="fixctl-" + role,
            tool_name=tool,
            hook_event_name="PreToolUse" if tool else "SubagentStop",
            cwd=str(t.wt),
            tool_input=fields,
        ),
        t.root,
    )


def verdict(t):
    return dict(
        head=t.head, evidence=observe(t)["evidence"], summary="Verified sums", verdict="approve", findings=[]
    )


def test_sealed_refresh_and_missing_receipt(tmp_path):
    t = fixture(tmp_path, "[governance]\nrequire_seals=true\n")
    cli(t, "verify")
    assert event(t, "fixer", "f", "Edit", file_path="calc.py")[0] == 0
    fix(t)
    cli(t, "verify")
    before = observe(t)
    assert not before["review_ready"] and before["blocker"]["code"] == "MISSING_FIXER_RECEIPT"
    path = t.artifacts / "verdict.json"

    def pre(actor):
        return event(t, "reviewer", actor, "Write", file_path=str(path), content=json.dumps(verdict(t)))

    assert pre("r")[0] == 2
    assert read(t.private / "pending")["actor"] == "host:f"
    assert event(t, "fixer", "f")[0] == 0
    assert observe(t)["review_ready"]
    assert pre("f")[0] == 2
    old = verdict(t)
    submit_review(t, old, "host:r")
    cli(t, "start", "--offline", "--refresh")
    assert not t.load("review")
    cli(t, "verify")
    assert observe(t)["review_ready"] and observe(t)["task"] == "review"
    with pytest.raises(ValueError):
        submit_review(t, old, "host:r")
    assert pre("r")[0] == 0
    path.write_text(json.dumps(verdict(t)))
    assert event(t, "reviewer", "r")[0] == 0
    assert observe(t)["task"] == "publish"
    revision(t)
    cli(t, "start", "--offline", "--refresh")
    assert not (t.private / "fixer").exists()
    cli(t, "verify")
    assert not observe(t)["review_ready"]


def test_policy_change_never_carries_identity(tmp_path):
    t = fixture(tmp_path)
    cli(t, "verify")
    fix(t)
    write(t.private / "fixer", dict(actor="host:a", head=t.head))
    (tmp_path / ".fixctl.toml").write_text("version=2\n[governance]\nrequire_seals=true\n")
    cli(t, "start", "--offline", "--refresh")
    assert not (t.private / "fixer").exists()


def test_review_channel_preflight(tmp_path, capsys):
    t = fixture(tmp_path)
    git(t.root, "config", "--local", "--unset", "fixctl.reviewer")
    cli(t, "start", "--offline", "--refresh")
    cli(t, "verify")
    fix(t)
    cli(t, "verify")
    capsys.readouterr()
    cli(t, "next", "--role", "main")
    now = json.loads(capsys.readouterr().out)
    assert now["review_ready"] and now["review_channel"] == "named_host"
    assert now["warnings"] == ["HOST_CAPABILITY_UNVERIFIED"]
    cli(t, "publish", ok=False)
    cli(t, "setup", "--runtime", "claude")
    assert observe(t)["review_ready"] and not observe(t).get("warnings")
    for rel in ("agents/fixctl-reviewer.md", "skills/fixctl/roles/reviewer.md", "settings.json"):
        (tmp_path / ".claude" / rel).unlink()
        now = observe(t)
        assert not now["review_ready"] and now["blocker"]["code"] == "NO_REVIEWER"
        assert "fixctl update" in now["next_action"]
        cli(t, "update")
        assert observe(t)["review_ready"]
    (tmp_path / ".claude/settings.json").write_text("{")
    assert not observe(t)["review_ready"]
    cli(t, "setup", "--runtime", "codex")
    assert observe(t)["review_ready"]
    cli(t, "publish", ok=False)


def test_next_waits_for_ticket_lock(tmp_path, capsys):
    t = fixture(tmp_path)
    capsys.readouterr()
    with t.locked():
        cli(t, "next")
        assert json.loads(capsys.readouterr().out)["task"] == "wait"
        cli(t, "verify", ok=False)
        assert json.loads(capsys.readouterr().err)["code"] == "TICKET_BUSY"
    cli(t, "next", "--wait", "1")
    assert json.loads(capsys.readouterr().out)["task"] == "investigate"


@pytest.mark.parametrize("missing", ["run.sh", "ac.json", "tests.sh"])
def test_missing_inputs(tmp_path, capsys, missing):
    t = fixture(tmp_path)
    (t.artifacts / "repro" / missing).unlink()
    capsys.readouterr()
    cli(t, "verify", ok=False)
    expected = "NO_PROJECT_TESTS" if missing == "tests.sh" else "MISSING_PROBE"
    assert json.loads(capsys.readouterr().err)["code"] == expected
    assert not t.load("evidence")
