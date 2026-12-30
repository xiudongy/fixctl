"""Local calculator fixture and independent scripted reviewer for tests only."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from fixctl.cli import main
from fixctl.store import Ticket, git, write

INVESTIGATION = dict(
    what="2 + 3 gives -1",
    where="calc.py add",
    why="The return expression subtracts b",
    proof="AC-1 exercises add(2, 3) on base",
)

ORACLE = """set -eu
if python3 -c 'from calc import add; assert add(2,3)==5'; then
  status=pass
else
  status=fail
fi
echo "{\\"ac\\":\\"AC-1\\",\\"status\\":\\"$status\\"}" > "$FIXCTL_AC_LOG"
python3 -c 'from calc import add; assert add(2,0)==2'
echo '{"ac":"AC-2","status":"pass"}' >> "$FIXCTL_AC_LOG"
test "$status" = pass
"""
REVIEWER = """import json,sys
request=json.load(sys.stdin)
assert 'instructions' in request
print(json.dumps(dict(head=request["head"],evidence=request["evidence"],verdict="approve",findings=[],summary="fixture")))
"""


def cli(t: Ticket, cmd: str, *flags: str, ok: bool = True) -> None:
    args = ["--repo", str(t.root), cmd]
    if cmd in ("start", "next", "verify", "publish"):
        args.append(t.id)
    result = main([*args, *flags])
    assert result == (0 if ok else 1), (cmd, flags, result)


def fixture(root: Path, config: str = "") -> Ticket:
    root = root.resolve()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Author")
    git(root, "config", "user.email", "author@example.org")
    git(root, "config", "commit.gpgsign", "false")
    (root / "calc.py").write_text("def add(a,b): return a-b\n")
    (root / ".gitignore").write_text("__pycache__/\n")
    t = Ticket(root, "468")
    cli(t, "setup")
    if config:
        (root / ".fixctl.toml").write_text("version=2\n" + config)
    git(root, "add", "calc.py", ".gitignore", ".fixctl.toml")
    git(root, "commit", "-m", "base")
    t.private.mkdir(parents=True, exist_ok=True)
    reviewer = t.private / "reviewer.py"
    reviewer.write_text(REVIEWER)
    git(root, "config", "--local", "fixctl.reviewer", f'"{sys.executable}" "{reviewer}"')
    cli(t, "start", "--offline", "--title", "Sum is wrong")
    repro = t.artifacts / "repro"
    write(
        repro / "ac.json",
        {
            "investigation": INVESTIGATION,
            "items": [
                dict(id="AC-1", kind="defect", description="positive sum"),
                dict(id="AC-2", kind="guard", description="zero"),
            ],
        },
    )
    (repro / "run.sh").write_text(ORACLE)
    (repro / "tests.sh").write_text("python3 test_calc.py\n")
    return t


def fix(t: Ticket) -> None:
    (t.wt / "calc.py").write_text("def add(a,b): return a+b\n")
    (t.wt / "test_calc.py").write_text("from calc import add\nassert add(2,3)==5\n")
    git(t.wt, "add", "calc.py", "test_calc.py")
    git(t.wt, "commit", "-m", "fix")


def revision(t: Ticket) -> None:
    with (t.wt / "test_calc.py").open("a") as file:
        file.write("assert add(-2,1)==-1\n")
    git(t.wt, "commit", "-am", "additional regression")


def report(t: Ticket, timeline: bool = False) -> dict:
    args = [sys.executable, "-m", "tools.ticket_report", "--repo", str(t.root), t.id]
    if timeline:
        args.append("--timeline")
    return json.loads(subprocess.check_output(args, cwd=Path(__file__).resolve().parents[1]))
