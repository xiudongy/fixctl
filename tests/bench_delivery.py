"""Offline paired CLI exercise. Stub reviewers and a local forge, no model calls or network."""

import contextlib
import io
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "20886084fb64c11a61cf0d1eee6c457daa4d434f"


def exercise(folder: Path, case: str) -> dict:
    from test_delivery_verifier import prepare, ui_script
    from test_investigation import commit_fix, investigate

    from fixctl.cli import main
    from fixctl.core.engine import compute_next
    from fixctl.core.models import Step

    start = time.perf_counter()
    if case.startswith("ui-"):
        repo, store = prepare(folder)
        criteria = store.read_json("ac.json")
        criteria["items"][0].update(level="ui", scenario="cart", submission=True, role="member")
        store.write_json("ac.json", criteria)
        ui = dict(
            mode="live",
            role="member",
            action="pay",
            page="/cart",
            outcome="wrong sum",
            side="base",
            capture="result.png",
            network=True,
            persisted=True,
        )
        change = case.removeprefix("ui-")
        if change in ui:
            ui[change] = {
                "mode": "mock",
                "role": "admin",
                "page": "/cart?id=1",
                "side": "fix",
                "capture": "absent.png",
                "network": False,
                "persisted": False,
            }.get(change, "")
        obs = dict(
            ac="AC-1", status="fail", level="ui", scenario="other" if change == "scenario" else "cart", ui=ui
        )
        store.path("repro/run.sh").write_text(ui_script(json.dumps(obs)))
        args = ["--repo", str(repo)]
        assert main([*args, "verify", "GH-8", "--side", "base"]) == 0
        return {"accepted": main([*args, "lint", "GH-8", "repro"]) == 0}

    cost = "expensive" if case == "expensive" else "fast"
    if case == "T0":
        from fixctl.core.config import load_config

        repo, store = prepare(folder)
        args, cfg = ["--repo", str(repo)], load_config(repo)
    else:
        args, store, cfg = investigate(
            folder, risk=case == "T3", options=f'environment_id="fixture-v1"\ncost="{cost}"'
        )
    assert cfg.forge.provider == "local" and cfg.tracker.provider == "local"
    legacy = "tier" in store.read_json("state.json")
    if legacy and case == "T3":
        store.write_json("state.json", {**store.read_json("state.json"), "tier": "T3"})

    def run(command, *flags):
        if main([*args, command, "GH-8", *flags]):
            raise RuntimeError((case, command, flags))

    def deliver():
        if legacy:
            run("risk")
        for name in ("related", "verify-tests"):
            run(name)
        if case == "resume":
            run("verify-tests")
        run("done", "fix")
        if cost == "fast":
            run("verify")
            if case == "resume":
                run("verify")
        review = compute_next(store, cfg)
        assert review.step == Step.REVIEW
        for issued in store.read().reviews:
            if issued.kind != "plan" and issued.head == store.read().head_sha:
                reply = dict(
                    review_id=issued.id, kind=issued.kind, head=issued.head, verdict="approve", findings=[]
                )
                if cost == "fast" and issued.kind in ("combined", "tests"):
                    from fixctl.core.evidence import evidence_digest

                    reply["evidence_digest"] = evidence_digest(store)
                store.write_json(issued.file, reply)
        run("done", "review")
        if cost == "expensive":
            run("verify")
            audit = compute_next(store, cfg)
            assert audit.step == Step.EVIDENCE
            store.write_json(
                Path(audit.result_file).name,
                dict(
                    kind="evidence",
                    review_id=audit.review_id,
                    head=store.read().head_sha,
                    verdict="approve",
                    findings=[],
                    evidence_digest=audit.brief.split("evidence_digest=")[1][:64],
                ),
            )
            run("done", "evidence")

    first = compute_next(store, cfg)
    if case == "T0":
        run("classify", "--t0" if legacy else "--conclusion", "duplicate")
    else:
        if first.action == "investigate":
            run("done", "investigate")
        else:
            run("done", "repro")
            run("done", "diagnose")
            if case != "T3":
                run("done", "scope")
        if case == "T3":
            plan = compute_next(store, cfg)
            assert plan.action == "review_plan"
            store.write_json(Path(plan.result_file).name, dict(verdict="approve", findings=[]))
            run("done", "scope")
        assert compute_next(store, cfg).step == Step.FIX
        commit_fix(store, test=case == "resume")
        deliver()
    assert compute_next(store, cfg).step == Step.PUBLISH
    run("publish")
    assert store.read().passed_gate(Step.PUBLISH)
    if case == "revision":
        from fixctl.core.git_ops import run_git

        run("revise", "--source", "review", "--summary", "expand the expression")
        wt = Path(store.read().worktree)
        (wt / "app/calc.py").write_text("def add(a, b):\n    return a + b\n")
        assert run_git(wt, "commit", "-am", "style").code == 0
        deliver()
        run("publish")
        assert len(store.read().revisions) == 1
    return {"seconds": round(time.perf_counter() - start, 4), "handoff_bytes": len(first.brief.encode())}


def paired(n: int) -> None:
    rng = random.Random(468)
    with tempfile.TemporaryDirectory() as temp:
        old = Path(temp) / "old"
        old.mkdir()
        archive = subprocess.check_output(["git", "archive", BASE, "fixctl"], cwd=ROOT)
        subprocess.run(["tar", "-x", "-C", old], input=archive, check=True)
        roots = {"base": old, "candidate": ROOT}
        cases = ["fast", "expensive", "resume", "T3", "T0", "revision"] * n
        cases.extend(
            "ui-" + c
            for c in [
                "mode",
                "role",
                "action",
                "outcome",
                "side",
                "page",
                "capture",
                "network",
                "persisted",
                "scenario",
                "valid",
            ]
        )
        rng.shuffle(cases)
        pairs = []
        for case in cases:
            row = {"case": case}
            for name in rng.sample(list(roots), 2):
                env = {**os.environ, "PYTHONPATH": str(roots[name]), "PYTHONDONTWRITEBYTECODE": "1"}
                output = subprocess.check_output(
                    [sys.executable, __file__, "--case", case], env=env, cwd=temp
                )
                row[name] = json.loads(output)
            pairs.append(row)
        ratios = [
            row["candidate"]["seconds"] / row["base"]["seconds"] for row in pairs if "seconds" in row["base"]
        ]
        print(
            json.dumps(
                dict(
                    base=BASE,
                    ratios={
                        "P50": statistics.median(ratios),
                        "P90": statistics.quantiles(ratios, n=10, method="inclusive")[8],
                    },
                    pairs=pairs,
                ),
                indent=2,
            )
        )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--case"]:
        log = io.StringIO()
        try:
            with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(log):
                result = exercise(Path(folder), sys.argv[2])
        except Exception:
            print(log.getvalue()[-800:], file=sys.stderr)
            raise
        print(json.dumps(result))
    else:
        paired(int(sys.argv[1]) if len(sys.argv) > 1 else 4)
