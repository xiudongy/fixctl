"""Exercise Git pushes against a temporary bare origin. Stub gh, never contact the network."""

import json
import sys

import pytest
from workload import cli, fix, fixture, revision

import fixctl.publish as forge
import fixctl.store as store
from fixctl.decision import observe
from fixctl.store import Ticket, git


@pytest.fixture
def upstream():
    return dict(title="wrong", body="private inputs", number=12, url="https://github.com/demo/repo/issues/12")


@pytest.fixture
def remote(tmp_path, monkeypatch, upstream):
    root = tmp_path / "repo"
    root.mkdir()
    old = fixture(root)
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(bare))
    git(root, "remote", "add", "origin", str(bare))
    git(root, "push", "origin", "main")
    for mod in (store, forge):
        monkeypatch.setattr(mod, "origin", lambda root: "demo/repo")
    uploader = tmp_path / "upload.py"
    uploader.write_text("""from pathlib import Path
import sys
out=Path(__file__).parent/"shared"
out.mkdir(exist_ok=True)
(out/sys.argv[1]).write_bytes(sys.stdin.buffer.read())
print("https://images.example.org/"+sys.argv[1])
""")
    git(root, "config", "--local", "fixctl.imageUploader", f'"{sys.executable}" "{uploader}"')
    events = []
    pulls = []
    original = store.run

    def run(root, *args, stdin=None, **kwargs):
        if args[0] != "gh":
            return original(root, *args, stdin=stdin, **kwargs)
        assert "demo/repo" in args
        if args[1] == "issue":
            return json.dumps(upstream)
        if args[2] == "list":
            for pr in pulls:
                pr["headRefOid"] = git(bare, "rev-parse", "refs/heads/fixctl/12")
            return json.dumps(pulls)
        assert isinstance(stdin, str)
        assert args[2] in ("create", "edit") and "private inputs" not in stdin
        assert "Fixes #12" in stdin and "AC-1 | fail | pass" in stdin
        (tmp_path / "body.md").write_text(stdin)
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
        (t.root / "calc.py").write_text("def add(a,b): return 0\n")
        git(t.root, "commit", "-am", "advance")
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


def visual_ticket(t: Ticket, share=True):
    """Turn the same calculator probe into paired UI evidence with distinct bytes."""
    from test_evidence import PNG
    from workload import ORACLE

    from fixctl.decision import submit_review

    cli(t, "start", "--refresh")
    repro = t.artifacts / "repro"
    spec = store.read(repro / "ac.json")
    spec["items"][0].update(level="ui", scenario="calculator", role="member")
    store.write(repro / "ac.json", spec)
    adapt = (
        """python3 - <<'PY'
import base64,json,os,zlib
from pathlib import Path
side=os.environ['FIXCTL_SIDE']
data=base64.b64decode('"""
        + PNG
        + """')
if side=='fix':
    chunk=b'pHYs'+bytes(9)
    data=data[:33]+(9).to_bytes(4,'big')+chunk+zlib.crc32(chunk).to_bytes(4,'big')+data[33:]
Path(os.environ['FIXCTL_CAPTURE_DIR'],'result.png').write_bytes(data)
log=Path(os.environ['FIXCTL_AC_LOG'])
rows=[json.loads(row) for row in log.read_text().splitlines()]
rows[0].update(level='ui',scenario='calculator',ui=dict(mode='live',side=side,role='member',action='add',page='/sum',outcome=rows[0]['status'],capture='result.png'))
log.write_text(''.join(json.dumps(row)+'\\n' for row in rows))
PY
"""
    )
    (repro / "run.sh").write_text(ORACLE.replace('test "$status"', adapt + 'test "$status"'))
    cli(t, "verify")
    state = observe(t)
    assert set(state["comparisons"]) == {"AC-1"}
    assert state["comparisons"]["AC-1"]["fix"] != state["comparisons"]["AC-1"]["base"]
    reply = dict(
        head=state["head"],
        evidence=state["evidence"],
        verdict="approve",
        findings=[],
        summary="structural fixture",
    )
    for invalid in ({}, {"AC-1": True}, {"AC-1": "share", "AC-2": "share"}):
        with pytest.raises(ValueError, match="visuals"):
            submit_review(t, dict(reply, visuals=invalid), "host:check")
    submit_review(t, dict(reply, visuals={"AC-1": "share" if share else "private"}), "host:check")


@pytest.mark.parametrize("later", [False, True])
def test_screenshot_draft(remote, tmp_path, later):
    t, events, _, bare = remote
    visual_ticket(t)
    preview = forge.publish(t, True, True)["preview"]
    assert "| Before | After |" in preview and "artifacts/" in preview
    assert not events and not (tmp_path / "shared").exists()
    if later:
        cli(t, "publish")
        assert not (tmp_path / "shared").exists() and "![" not in (tmp_path / "body.md").read_text()
    cli(t, "publish", "--screenshots")
    body = (tmp_path / "body.md").read_text()
    assert "private inputs" not in body and "artifacts/" not in body
    assert "AC-2 Before" not in body
    assert "AC-1 Before" in body and "AC-1 After" in body
    keys = []
    for side in ("base", "fix"):
        capture = t.path / observe(t)["comparisons"]["AC-1"][side]
        key = store.sha(capture) + ".png"
        assert (tmp_path / "shared" / key).read_bytes() == capture.read_bytes()
        assert f"https://images.example.org/{key}" in body
        keys.append(key)
    assert body.index(keys[0]) < body.index(keys[1])
    assert ".png" not in git(bare, "ls-tree", "-r", "--name-only", t.branch)
    cli(t, "publish", "--screenshots")
    assert events == (["create", "edit"] if later else ["create"])


@pytest.mark.parametrize("failure", ["private", "changed", "uploader", "metadata", "unsafe_url", "config"])
def test_no_publication_on_image_failure(remote, tmp_path, failure):
    t, events, _, bare = remote
    visual_ticket(t, share=failure != "private")
    if failure == "changed":
        (t.path / observe(t)["comparisons"]["AC-1"]["fix"]).write_bytes(b"changed")
    if failure == "config":
        git(t.root, "config", "fixctl.imageUploader", "never-run")
    if failure == "metadata":
        (t.root / ".env").write_text("AC_TOKEN=" + t.head)
    if failure == "uploader":
        (tmp_path / "upload.py").write_text("raise SystemExit(1)")
    if failure == "unsafe_url":
        (tmp_path / "upload.py").write_text("print('https://example.org/test.png?private=1')")
    cli(t, "publish", "--screenshots", ok=False)
    assert not events and not git(bare, "branch", "--list", t.branch)
    assert not (tmp_path / "shared").exists()


def test_issue_formatting_preserves_review(remote, upstream):
    t, events, _, bare = remote
    upstream.update(title=" wrong ", body="\r\nprivate inputs\r\n")
    cli(t, "publish", "--dry-run")
    cli(t, "publish")
    assert events == ["create"] and git(bare, "rev-parse", t.branch) == t.head


def test_issue_changes_block_preview_and_push(remote, upstream):
    t, events, _, bare = remote
    original = upstream.copy()
    for field, value in (
        ("number", 7),
        ("url", "other"),
        ("title", "new"),
        ("body", "private  inputs"),
        ("body", "    private inputs"),
    ):
        upstream.update(original, **{field: value})
        cli(t, "publish", "--dry-run", ok=False)
        cli(t, "publish", ok=False)
    assert not events and not git(bare, "branch", "--list", t.branch)


@pytest.mark.parametrize(
    "path", ["", "docs/guide.md", "README.md", "other.py", "docs/AGENTS.md", "docs/tool.sh"]
)
def test_advanced_base(remote, tmp_path, path):
    t, events, _, bare = remote
    peer = tmp_path / "peer"
    git(tmp_path, "clone", "-b", "main", str(bare), str(peer))
    if path:
        (peer / path).parent.mkdir(exist_ok=True)
        (peer / path).write_text("update")
        git(peer, "add", path)
    git(
        peer,
        "-c",
        "user.name=Peer",
        "-c",
        "user.email=peer@example.org",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--allow-empty",
        "-m",
        "advance",
    )
    git(peer, "push", "origin", "main")
    before = observe(t)
    allowed = path in ("", "docs/guide.md", "README.md")
    cli(t, "publish", "--dry-run", ok=allowed)
    cli(t, "publish", ok=allowed)
    if allowed:
        body = (tmp_path / "body.md").read_text()
        assert before["base"] in body and git(peer, "rev-parse", "HEAD") in body
        assert events == ["create"]
        assert git(bare, "rev-parse", t.branch) == before["head"]
        assert observe(t)["evidence"] == before["evidence"]
    else:
        assert not events and not git(bare, "branch", "--list", t.branch)


def test_offline_docs_overlap_and_rewritten_history(tmp_path, capsys):
    t = fixture(tmp_path)
    cli(t, "verify")
    fix(t)
    for repo in (t.wt, t.root):
        (repo / "README.md").write_text(str(repo))
        git(repo, "add", "README.md")
        git(repo, "commit", "-m", "readme")
    cli(t, "verify", "--review")
    cli(t, "publish", ok=False)
    git(t.root, "revert", "--no-edit", "HEAD")
    cli(t, "publish", "--dry-run")
    git(t.root, "checkout", "--orphan", "rewrite")
    git(t.root, "commit", "-m", "same tree, new history")
    capsys.readouterr()
    cli(t, "publish", ok=False)
    assert "start --refresh" in capsys.readouterr().err


def test_base_moves_during_preflight(remote, monkeypatch):
    t, events, _, bare = remote
    render = forge.render

    def advance(t, now):
        git(t.root, "commit", "--allow-empty", "-m", "another change")
        git(t.root, "push", "origin", "main")
        return render(t, now)

    monkeypatch.setattr(forge, "render", advance)
    cli(t, "publish", ok=False)
    assert not events and not git(bare, "branch", "--list", t.branch)
    monkeypatch.setattr(forge, "render", render)
    cli(t, "publish")
    assert events == ["create"]


def test_offline_checks_base_before_receipt(tmp_path, monkeypatch):
    t = fixture(tmp_path)
    cli(t, "verify")
    fix(t)
    cli(t, "verify", "--review")
    render = forge.render

    def advance(t, now):
        (t.root / "calc.py").write_text("pass")
        git(t.root, "commit", "-am", "advance")
        return render(t, now)

    monkeypatch.setattr(forge, "render", advance)
    cli(t, "publish", ok=False)
    assert observe(t)["task"] == "publish"


def test_ui_reviewer_can_request_evidence_or_reject_without_sharing(remote):
    from fixctl.decision import submit_review

    t, events, _, _ = remote
    visual_ticket(t)
    cli(t, "verify", "--rerun")
    state = observe(t)
    reply = dict(head=t.head, evidence=state["evidence"], summary="Inconsistent fixture")
    submit_review(t, dict(reply, request="needs_evidence"), "host:check")
    assert observe(t)["needs_evidence"]
    submit_review(t, dict(reply, verdict="changes_requested", findings=["mismatched PNG"]), "host:check")
    assert observe(t)["task"] == "fix"
    cli(t, "publish", "--screenshots", ok=False)
    assert not events
