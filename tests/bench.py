"""Compare common delivery cases against the unmodified PR #7 archive, offline."""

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
BASE = "284c7045ace32c5cfc60e124cb618e4952ebdbb3"


def candidate(tmp: Path, case: str) -> dict:
    from workload import INVESTIGATION, REVIEWER, cli

    from fixctl.decision import observe
    from fixctl.store import Ticket, git, write

    start = time.perf_counter()
    repo = tmp / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    for name in ("app", "tests"):
        (repo / name).mkdir()
    (repo / "app/calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "tests/test_calc.py").write_text(
        "from app.calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    )
    (repo / ".fixctl.toml").write_text("""version = 2
test_command = "python3 -c 'import app.calc; assert app.calc.add(2, 3) == 5'"
[verifier]
environment_id="fixture-v1"
""")
    git(repo, "add", "app", "tests", ".fixctl.toml")
    git(repo, "commit", "-m", "initial")
    t = Ticket(repo, "8")
    path = tmp / "reviewer.py"
    path.write_text(REVIEWER)
    git(repo, "config", "--local", "fixctl.reviewer", f'"{sys.executable}" "{path}"')
    cli(t, "start", "--offline", "--title", "add")
    probe = t.artifacts / "repro"
    write(
        probe / "ac.json",
        {
            "investigation": dict(INVESTIGATION, where="app/calc.py add"),
            "items": [dict(id="AC-1", kind="defect", description="sum")],
        },
    )
    (
        probe / "run.sh"
    ).write_text("""python3 -c 'import app.calc; assert app.calc.add(2, 3) == 5' >/dev/null 2>&1
if [ $? -eq 0 ]; then
  echo '{"ac":"AC-1","status":"pass","level":"unit"}' >> "$FIXCTL_AC_LOG"
  exit 0
else
  echo '{"ac":"AC-1","status":"fail","level":"unit"}' >> "$FIXCTL_AC_LOG"
  exit 1
fi
""")
    cli(t, "verify")
    (t.wt / "app/calc.py").write_text("def add(a,b): return a+b\n")
    if case == "resume":
        (t.wt / "tests/test_calc.py").write_text(
            "from app.calc import add\n\ndef test_add(): assert add(3,4)==7\n"
        )
    git(t.wt, "commit", "-am", "fix")
    if case == "resume":
        cli(t, "verify")
    cli(t, "verify", "--review")
    cli(t, "publish")
    if case == "revision":
        (t.wt / "app/calc.py").write_text("def add(a, b):\n    return a + b\n")
        git(t.wt, "commit", "-am", "style")
        cli(t, "verify", "--review")
        cli(t, "publish")
    assert observe(t)["task"] == "done"
    return {"seconds": round(time.perf_counter() - start, 4)}


def paired(n: int):
    rng = random.Random(468)
    cases = ["fast", "resume", "revision"] * n
    rng.shuffle(cases)
    with tempfile.TemporaryDirectory() as tmp:
        archive = subprocess.check_output(["git", "archive", BASE, "fixctl", "tests"], cwd=ROOT)
        subprocess.run(["tar", "-x", "-C", tmp], input=archive, check=True)
        pairs = []
        for case in cases:
            pair = {"case": case}
            for name in rng.sample(["base", "candidate"], 2):
                script, root = (
                    (Path(tmp) / "tests/bench_delivery.py", tmp)
                    if name == "base"
                    else (Path(__file__), str(ROOT))
                )
                env = dict(os.environ, PYTHONPATH=root, PYTHONDONTWRITEBYTECODE="1")
                pair[name] = json.loads(
                    subprocess.check_output([sys.executable, str(script), "--case", case], env=env, cwd=tmp)
                )
            pairs.append(pair)
        ratios = [r["candidate"]["seconds"] / r["base"]["seconds"] for r in pairs]
        print(
            json.dumps(
                dict(
                    base=BASE,
                    P50=statistics.median(ratios),
                    P90=statistics.quantiles(ratios, n=10, method="inclusive")[8],
                    pairs=pairs,
                ),
                indent=2,
            )
        )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--case"]:
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            result = candidate(Path(tmp).resolve(), sys.argv[2])
        print(json.dumps(result))
    else:
        paired(int(sys.argv[1]) if len(sys.argv) > 1 else 4)
