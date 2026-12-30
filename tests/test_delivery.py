"""Recovery, isolation, context and measurement contracts."""

import json

import pytest
from workload import cli, fix, fixture, report, revision

from fixctl.decision import observe, submit_review
from fixctl.store import write


def review(t, **fields):
    now = observe(t)
    return dict(head=now["head"], evidence=now["evidence"], summary="check exact value", **fields)


def ready(t):
    cli(t, "verify")
    fix(t)
    cli(t, "verify")


def test_supplement_reopens_review_without_new_commit_or_probe(tmp_path):
    t = fixture(tmp_path)
    ready(t)
    approval = review(t, verdict="approve", findings=[])
    request = review(t, request="needs_evidence")
    submit_review(t, request, "host:r")
    pending = observe(t)
    assert pending["task"] == "review" and pending["needs_evidence"] == request["summary"]
    assert not pending["verdict"]
    with pytest.raises(ValueError):
        submit_review(t, approval, "host:r")
    cli(t, "publish", ok=False)
    cli(t, "verify", "--review", ok=False)
    file = tmp_path / "result.json"
    result = dict(head=t.head, evidence=pending["evidence"], observation="add(3, 2) returned 5")
    for invalid in [dict(head="old"), dict(evidence="old"), dict(observation=" "), dict(verdict="approve")]:
        write(file, result | invalid)
        cli(t, "verify", "--supplement", str(file), ok=False)
    write(file, result)
    cli(t, "verify", "--supplement", str(file))
    current = observe(t)
    assert current["head"] == approval["head"] and current["evidence"] != approval["evidence"]
    assert current["task"] == "review" and "needs_evidence" not in current
    assert len(list(t.artifacts.glob("*/probe.log"))) == 2
    assert t.load("evidence")["supplements"][0]["observation"] == result["observation"]
    cli(t, "verify", "--supplement", str(file), ok=False)
    with pytest.raises(ValueError):
        submit_review(t, approval, "host:r")
    cli(t, "publish", ok=False)
    submit_review(t, review(t, verdict="approve", findings=[]), "host:r")
    cli(t, "publish")
    revision(t)
    cli(t, "verify")
    assert "supplements" not in t.load("evidence")


def test_supplement_request_survives_rerun_and_cannot_approve(tmp_path):
    t = fixture(tmp_path)
    ready(t)
    for extra in [dict(verdict="approve", findings=[]), dict(request="typo"), dict(findings=["bug"])]:
        with pytest.raises(ValueError):
            submit_review(t, review(t, request="needs_evidence") | extra, "host:r")
    submit_review(t, review(t, request="needs_evidence"), "host:r")
    cli(t, "verify", "--rerun")
    assert observe(t)["needs_evidence"]
    submit_review(t, review(t, verdict="changes_requested", findings=["wrong sum"]), "host:r")
    assert observe(t)["task"] == "fix"


ISOLATED = '[verifier]\nisolated_checks=true\nenvironment_id="calc-v1"\n'


def test_retry_keeps_only_valid_isolated_checks(tmp_path):
    t = fixture(tmp_path, 'test_command="echo passed"\n' + ISOLATED)
    (t.artifacts / "repro/tests.sh").write_text('test -e "$FIXCTL_TICKET_DIR/up"')
    cli(t, "verify")
    fix(t)
    cli(t, "verify", ok=False)
    assert not observe(t)["green"]
    cli(t, "publish", ok=False)
    (t.path / "up").touch()
    cli(t, "verify", "--review")
    assert len(list(t.artifacts.glob("*/probe.log"))) == 2
    assert len(list(t.artifacts.glob("*/tests-0.log"))) == 1
    assert len(list(t.artifacts.glob("*/tests-1.log"))) == 2
    next(t.artifacts.glob("*/tests-0.log")).write_text("changed")
    cli(t, "publish", ok=False)
    cli(t, "verify")
    assert observe(t)["task"] == "review"
    cli(t, "verify", "--rerun")
    assert len(list(t.artifacts.glob("*/probe.log"))) == 4


def test_scoped_views_and_usage(tmp_path, capsys):
    t = fixture(tmp_path)
    ready(t)
    submit_review(t, review(t, verdict="changes_requested", findings=["private diagnosis"]), "host:r")

    def view(*args):
        capsys.readouterr()
        cli(t, "next", *args)
        return json.loads(capsys.readouterr().out)

    assert view("--role", "fixer")["findings_file"] == "review.json"
    assert "private diagnosis" not in str(view("--role", "reviewer"))
    assert view("--role", "investigator")["base_log"].endswith("/probe.log")
    assert report(t)["usage"] is None
    sample = dict(ticket=t.id, id="a", input=120, cached=90, output=12)
    rows = [
        sample,
        sample,
        dict(sample, id="b"),
        dict(sample, id="bad", cached=200),
        dict(sample, ticket="other", id="different"),
        dict(sample, input=True),
    ]
    usage = t.path / "usage.jsonl"
    usage.write_text("\n".join(json.dumps(r) for r in rows) + "\ninvalid\n")
    events = t.private / "events.jsonl"
    before = events.read_bytes()
    stats = report(t, True)
    assert stats["usage"] == dict(
        requests=2, skipped=4, total=264, cached=180, uncached_plus_output=84, cost_microusd=None
    )
    assert stats["counts"]["changes_requested"] == 1
    assert stats["engineering_seconds"] is None
    assert "private diagnosis" not in str(stats["timeline"])
    assert events.read_bytes() == before
    usage.write_text(json.dumps(dict(sample, cached=None)))
    assert report(t)["usage"]["uncached_plus_output"] is None
    revision(t)
    cli(t, "verify", "--review")
    cli(t, "publish", "--dry-run")
    assert report(t)["first_published_at"] is None
    cli(t, "publish")
    stats = report(t)
    assert stats["engineering_seconds"] > 0
    cli(t, "publish")
    assert stats == report(t)


def test_isolated_workers_overlap_and_failed_view_expires(tmp_path, capsys):
    # Rendezvous proves actual overlap without comparing wall-clock durations.
    rendezvous = """
cd "$FIXCTL_TICKET_DIR"
echo "$FIXCTL_RUN_ID" > "$1"
for i in {1..200}; do
  if test -s "$2"; then exit 0; fi
  sleep .1
done
exit 2
"""
    t = fixture(tmp_path, ISOLATED + "workers=2\n")
    repro = t.artifacts / "repro"
    script = repro / "run.sh"
    script.write_text(script.read_text() + "\nset -- probe test\n" + rendezvous)
    (repro / "tests.sh").write_text(
        'set -- test probe\n(test -e "$FIXCTL_TICKET_DIR/ready" || echo private-diagnostic)\n'
        + "(\n"
        + rendezvous
        + '\n) || exit 2\ntest -e "$FIXCTL_TICKET_DIR/ready"\n'
    )
    cli(t, "verify")
    fix(t)
    cli(t, "verify", ok=False)
    assert (t.path / "probe").read_text() != (t.path / "test").read_text()
    capsys.readouterr()
    cli(t, "next", "--failed")
    out = capsys.readouterr().out
    assert "private-diagnostic" not in out
    assert report(t)["failed_verifications"] == 1
    assert report(t)["verification_seconds"] > 0
    (failed,) = json.loads(out)["failures"]
    assert failed["phase"] == "tests-0" and failed["exit"] == 1
    assert "private-diagnostic" in (t.path / failed["log"]).read_text()
    probe_finished = bool(t.load("evidence").get("partial", {}).get("run"))
    (t.path / "ready").touch()
    cli(t, "verify")
    assert observe(t)["task"] == "review"
    capsys.readouterr()
    cli(t, "next", "--failed")
    assert json.loads(capsys.readouterr().out)["failures"] == []
    assert len(list(t.artifacts.glob("*/probe.log"))) == (2 if probe_finished else 3)


@pytest.mark.parametrize(
    "settings",
    [
        'python="uv run python"',
        "python=[]",
        'python=["python", 1]',
        'python=[" "]',
        "isolated_checks=true",
        "workers=2",
        "workers=0",
        "workers=true",
        "isolated_checks=true\nenvironment_id=' '",
        'isolated_checks="false"',
    ],
)
def test_unsafe_verifier_configuration(tmp_path, settings):
    from fixctl.store import settings as load_settings

    (tmp_path / ".fixctl.toml").write_text("version=2\n[verifier]\n" + settings)
    with pytest.raises(ValueError):
        load_settings(tmp_path)


def test_failed_retry_after_revision_does_not_mix_heads(tmp_path):
    t = fixture(tmp_path, ISOLATED)
    (t.artifacts / "repro/tests.sh").write_text('test -e "$FIXCTL_TICKET_DIR/ready"')
    cli(t, "verify")
    fix(t)
    cli(t, "verify", ok=False)
    first = t.load("evidence")["partial"]
    revision(t)
    (t.path / "ready").touch()
    cli(t, "verify")
    current = t.load("evidence")["fix"]
    assert current["run"] != first["run"]
    assert all(row["commit"] == t.head for row in [current, *current["tests"]])


def test_external_review_requests_then_consumes_supplement(tmp_path):
    t = fixture(tmp_path)
    (t.private / "reviewer.py").write_text("""
import json,sys
from pathlib import Path
request = json.load(sys.stdin)
proof = json.loads((Path(request["directory"]) / "evidence.json").read_text())
reply = dict(head=request["head"], evidence=request["evidence"], summary="Check the inverse case")
if proof.get("supplements"):
    assert proof["supplements"][-1]["observation"] == "3+2=5"
    reply.update(verdict="approve", findings=[])
else:
    reply.update(request="needs_evidence")
print(json.dumps(reply))
""")
    ready(t)
    cli(t, "verify", "--review")
    pending = observe(t)
    assert pending["needs_evidence"] == "Check the inverse case"
    path = tmp_path / "observed.json"
    write(path, dict(head=t.head, evidence=pending["evidence"], observation="3+2=5"))
    cli(t, "verify", "--supplement", str(path), "--review")
    assert observe(t)["task"] == "publish"
    assert "3+2=5" not in (t.path / "review.json").read_text()
    proof = t.path / "evidence.json"
    proof.write_text(proof.read_text().replace("3+2=5", "3+2=6"))
    cli(t, "publish", ok=False)


def test_default_retry_preserves_shared_checkout_contract(tmp_path):
    t = fixture(tmp_path)
    (t.artifacts / "repro/tests.sh").write_text('test -e "$FIXCTL_TICKET_DIR/up"')
    cli(t, "verify")
    fix(t)
    cli(t, "verify", ok=False)
    assert "partial" not in t.load("evidence")
    (t.path / "up").touch()
    cli(t, "verify")
    assert len(list(t.artifacts.glob("*/probe.log"))) == 3
    assert observe(t)["task"] == "review"
