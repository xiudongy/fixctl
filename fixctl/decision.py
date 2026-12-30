"""One read-only observation, one decision. No scheduling state."""

from __future__ import annotations

import hashlib
import json
import shlex
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path

from fixctl.errors import Blocked, diagnostic
from fixctl.events import record
from fixctl.integrations import integration_reports, ready_runtimes
from fixctl.proof import explain as explain_plan
from fixctl.proof import unchanged, valid
from fixctl.store import Record, Ticket, digest, read, require, run, sha, write


@dataclass(frozen=True)
class Observation:
    head: str
    red: bool
    changed: bool
    green: bool
    verdict: str = ""
    published: bool = False


def decide(f: Observation) -> str:
    if not f.red:
        return "investigate"
    if not f.changed or f.verdict == "changes_requested":
        return "fix"
    if not f.green:
        return "verify"
    if f.verdict != "approve":
        return "review"
    return "done" if f.published else "publish"


def check_author(t: Ticket, head: str, actor: str | None = None) -> None:
    path = t.private / "fixer"
    fix = read(path) if path.is_file() else {}
    if t.load("issue")["seals"]:
        if fix.get("head") != head or not str(fix.get("actor", "")).startswith("host:"):
            raise Blocked(
                "MISSING_FIXER_RECEIPT",
                "Missing host role seals for this HEAD",
                "Finish the named fixctl-fixer host session on this commit before dispatching review.",
            )
        require(actor is None or actor.startswith("host:"), "Use a named host reviewer")
    if actor is not None and actor == fix.get("actor"):
        raise Blocked(
            "SELF_REVIEW", "Fixer cannot review its patch", "Assign a different independent reviewer."
        )


def checked_reviewer(t: Ticket, issue: Record) -> str:
    program = t.reviewer()
    if hashlib.sha256(program.encode()).hexdigest() != issue["reviewer"]:
        raise Blocked(
            "REVIEWER_CHANGED",
            "External reviewer configuration changed",
            "Inspect configuration and start --refresh or use a named host reviewer.",
        )
    return program


def guidance(t: Ticket, result: Record, issue: Record) -> None:
    task = result["task"]
    result["review_ready"] = False
    result["review_channel"] = (
        "named_host" if issue["seals"] or issue["reviewer"] == hashlib.sha256(b"").hexdigest() else "external"
    )
    result["author_mode"] = "named_fixer" if issue["seals"] else "worktree"
    result["next_action"] = {
        "investigate": "prepare_probe",
        "fix": "resolve_findings" if result["verdict"] else "fix_and_commit",
        "verify": f"fixctl verify {t.id}",
        "review": "dispatch_independent_reviewer",
        "publish": f"fixctl publish {t.id} --dry-run",
        "done": "stop",
    }[task]
    if task not in ("verify", "review"):
        return
    try:
        check_author(t, result["head"])
        if task != "review":
            return
        if result.get("needs_evidence"):
            action = f"fixctl verify {t.id} --supplement FILE"
            raise Blocked("NEEDS_EVIDENCE", "Answer the pending observation request", action)
        if not issue["seals"] and checked_reviewer(t, issue):
            result["next_action"] = f"fixctl verify {t.id} --review"
        else:
            reports = integration_reports(t.root)
            if reports and not ready_runtimes(reports):
                raise Blocked(
                    "NO_REVIEWER",
                    "Incomplete reviewer integration",
                    "Run fixctl doctor and repair the reviewer with fixctl update.",
                )
            if not reports and not (t.private / "fixer").is_file():
                raise Blocked(
                    "NO_REVIEWER",
                    "No independent review integration detected",
                    "Confirm a named host integration or configure fixctl.reviewer and refresh.",
                )
        result["review_ready"] = True
    except Blocked as exc:
        result.update(blocker=diagnostic(exc), next_action=exc.action)


def observe(t: Ticket, *, explain: bool = False) -> Record:
    issue = t.load("issue")
    require(issue, "Run start first")
    base = issue["base"]
    proof = t.load("evidence")
    files = unchanged(t, issue, proof)
    head = t.check_head(base) if explain else t.head
    # One read-only view can share digests. Never reuse them across commands or reviewer calls.
    digest_of = cache(digest) if explain else digest
    red = valid(t, proof.get("base", {}), base, digest_of=digest_of)
    green = red and head != base and valid(t, proof.get("fix", {}), head, digest_of=digest_of)
    receipt = sha(t.path / "evidence.json") if proof else ""
    review = t.load("review")
    verdict = ""
    if review.get("head") == head and (
        review["verdict"] == "changes_requested" or (green and review["evidence"] == receipt)
    ):
        verdict = review["verdict"]
        if issue["seals"] and verdict == "approve":
            check_author(t, head, review["actor"])
    publication = t.private / "published"
    published = read(publication) if publication.exists() else {}
    current = bool(
        published
        and published["evidence"] == receipt
        and published["head"] == head
        and review
        and published["review"] == sha(t.path / "review.json")
    )
    facts = Observation(head, red, head != base, green, verdict, current)
    action = decide(facts)
    result: Record = dict(
        ticket=t.id,
        task=action,
        base=base,
        **asdict(facts),
        evidence=receipt,
        directory=str(t.path),
        worktree=str(t.wt),
        offline=issue["offline"],
    )
    if green and proof["base"].get("captures"):
        result["comparisons"] = {
            key: {
                side: f"artifacts/{proof[side]['run']}/{proof[side]['captures'][key]['file']}"
                for side in ("base", "fix")
            }
            for key in proof["base"]["captures"]
        }
    if action == "done":
        result["url"] = published["url"]
        result["screenshots"] = published.get("screenshots", False)
    if verdict == "changes_requested":
        result["findings"] = review["findings"]
    if action == "review" and review.get("head") == head and review.get("request"):
        answers = proof.get("supplements", [])
        if not answers or answers[-1]["request_digest"] != sha(t.path / "review.json"):
            result["needs_evidence"] = review["summary"]
    guidance(t, result, issue)
    if explain:
        result["verification"] = explain_plan(t, issue, proof, head, files, digest_of)
    return result


def supplement(t: Ticket, path: Path) -> None:
    """Bind a diagnostic observation to one open request. Never grant AC credit."""
    now = observe(t)
    require("needs_evidence" in now, "No evidence requested for current proof")
    require(path.is_file() and path.stat().st_size <= 16384, "Supply a JSON file up to 16 KiB")
    answer = read(path)
    require(
        set(answer) == {"head", "evidence", "observation"}
        and answer["head"] == now["head"]
        and answer["evidence"] == now["evidence"]
        and isinstance(answer["observation"], str)
        and answer["observation"].strip(),
        "Supply current head, evidence and a nonempty observation",
    )
    proof = t.load("evidence")
    proof.setdefault("supplements", []).append(
        dict(**answer, request=now["needs_evidence"], request_digest=sha(t.path / "review.json"))
    )
    t.pin("evidence", proof)


def submit_review(t: Ticket, data: Record, actor: str) -> None:
    now = observe(t)
    require(now["task"] == "review", "Review requires current proof with no outstanding rejection")
    require(data.get("head") == now["head"] and data.get("evidence") == now["evidence"], "Stale review")
    verdict = data.get("verdict", "")
    findings = data.get("findings", [])
    if "needs_evidence" in now:
        require(verdict == "changes_requested", "Supply the requested evidence before approval")
    if "request" in data:
        require(
            data["request"] == "needs_evidence" and set(data) == {"head", "evidence", "summary", "request"},
            "Request evidence separately from a verdict",
        )
    else:
        require(
            isinstance(data.get("findings"), list)
            and ((verdict == "approve" and not findings) or (verdict == "changes_requested" and findings)),
            "Approve without findings or request changes with findings",
        )
    require(isinstance(data.get("summary"), str) and data["summary"].strip(), "Explain the review")
    check_author(t, now["head"], actor)
    visuals = data.get("visuals", {}) if verdict == "approve" else {}
    require(
        isinstance(visuals, dict)
        and (verdict != "approve" or visuals.keys() == now.get("comparisons", {}).keys())
        and all(v in ("private", "share") for v in visuals.values()),
        "Review both images and mark each UI AC private or share in visuals",
    )
    review = dict(
        visuals=visuals,
        head=now["head"],
        evidence=now["evidence"],
        actor=actor,
        verdict=verdict,
        findings=findings,
        summary=data["summary"],
    )
    if "request" in data:
        review["request"] = data["request"]
    write(t.artifacts / f"review-{now['evidence']}.json", review)
    t.pin("review", review)
    record(
        t,
        verdict or "needs_evidence",
        head=now["head"],
        run=t.load("issue")["run"],
        evidence=now["evidence"],
        findings=len(findings),
    )


def external_review(t: Ticket) -> None:
    request = observe(t)
    if request["task"] in ("done", "publish"):
        return
    require(request["task"] == "review", "No independent review due")
    require("needs_evidence" not in request, "Supply the requested evidence before review")
    issue = t.load("issue")
    check_author(t, request["head"])
    require(not issue["seals"], "Use named host agents for sealed review")
    command = shlex.split(checked_reviewer(t, issue))
    if not command:
        raise Blocked(
            "NO_REVIEWER",
            "No external reviewer configured",
            "Use a named host reviewer or configure fixctl.reviewer and start --refresh.",
        )
    request["instructions"] = Path(__file__).parent.joinpath("skill/roles/reviewer.md").read_text()
    response = run(t.root, *command, stdin=json.dumps(request), timeout=900)
    submit_review(t, json.loads(response), "external")
