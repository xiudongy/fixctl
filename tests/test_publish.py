"""Exercise Git pushes against a temporary bare origin. Stub gh, never contact the network."""

import json

import pytest
from workload import cli, fix, fixture, revision

import fixctl.publish as forge
import fixctl.store as store
from fixctl.decision import observe
from fixctl.store import Ticket, git


@pytest.fixture
def remote(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    old = fixture(root)
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(bare))
    git(root, "remote", "add", "origin", str(bare))
    git(root, "push", "origin", "main")
    for mod in (store, forge):
        monkeypatch.setattr(mod, "origin", lambda root: "demo/repo")
    events = []
    pulls = []
    original = store.run

    def run(root, *args, stdin=None, **kwargs):
        if args[0] != "gh":
            return original(root, *args, stdin=stdin, **kwargs)
        assert "demo/repo" in args
        if args[1] == "issue":
            return json.dumps(
                dict(
                    title="wrong",
                    body="private inputs",
                    number=12,
                    url="https://github.com/demo/repo/issues/12",
                )
            )
        if args[2] == "list":
            for pr in pulls:
                pr["headRefOid"] = git(bare, "rev-parse", "refs/heads/fixctl/12")
            return json.dumps(pulls)
        assert isinstance(stdin, str)
        assert args[2] in ("create", "edit") and "private inputs" not in stdin
        assert "Fixes #12" in stdin and "AC-1 | fail | pass" in stdin
        events.append(args[2])
        url = "https://github.com/demo/repo/pull/19"
        if args[2] == "create":
            assert "--draft" in args
            pulls.append(dict(number=19, isDraft=True, baseRefName="main", isCrossRepository=False, url=url))
        return url

    monkeypatch.setattr(forge, "run", run)
    monkeypatch.setattr(store, "run", run)
    t = Ticket(root, "12")
    cli(t, "start")
    for p in (old.artifacts / "repro").iterdir():
        (t.artifacts / "repro" / p.name).write_bytes(p.read_bytes())
    cli(t, "verify")
    fix(t)
    cli(t, "verify", "--review")
    return t, events, pulls, bare


def test_publish_resume_and_revision(remote):
    t, events, pulls, bare = remote
    cli(t, "publish", "--dry-run")
    assert not events and not git(bare, "branch", "--list", t.branch)
    cli(t, "publish")
    cli(t, "publish")
    assert events == ["create"]
    assert observe(t)["url"] == pulls[0]["url"]
    revision(t)
    cli(t, "verify", "--review")
    cli(t, "publish")
    assert events == ["create", "edit"]
    assert git(bare, "rev-parse", t.branch) == t.head


def test_ready_pr_untouched(remote):
    t, events, pulls, bare = remote
    cli(t, "publish")
    before = t.head
    pulls[0]["isDraft"] = False
    revision(t)
    cli(t, "verify", "--review")
    cli(t, "publish", ok=False)
    assert events == ["create"] and git(bare, "rev-parse", t.branch) == before


@pytest.mark.parametrize("error", ["drift", "privacy", "dirty", "stale"])
def test_never_push_on_error(remote, error, monkeypatch):
    t, events, _, bare = remote
    if error == "drift":
        git(t.root, "commit", "--allow-empty", "-m", "advance")
        git(t.root, "push", "origin", "main")
    elif error == "privacy":
        (t.root / ".env").write_text("AC_TOKEN=" + t.head)
    elif error == "dirty":
        (t.wt / "test_calc.py").write_text("pass")
    else:
        render = forge.render

        def mutate(t, now):
            text = render(t, now)
            revision(t)
            return text

        monkeypatch.setattr(forge, "render", mutate)
    cli(t, "publish", ok=False)
    assert not events and not git(bare, "branch", "--list", t.branch)
