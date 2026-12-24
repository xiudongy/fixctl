"""Record the run shown on the site. Uses the fixctl source in this checkout, offline, in a temporary repository.

    npm run record        # writes src/recording.json

Nothing in the output is written by hand. The temporary path is replaced by /work/shop.
The reviewer is REVIEWER below, a small script. A real project would configure an agent or another program.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent
SOURCE = SITE.parent
SHOWN = "/work/shop"
ISSUE = "Export drops the last orders"

EXPORT = '''\
"""Split orders into batches. Each batch becomes one CSV file."""

BATCH = 50


def batches(orders):
    count = len(orders) // BATCH
    return [orders[i * BATCH:(i + 1) * BATCH] for i in range(count)]
'''
TESTS = '''\
import unittest

from export import batches


class ExportTest(unittest.TestCase):
    def test_first_batch(self):
        orders = list(range(1, 101))
        self.assertEqual(batches(orders)[0], orders[:50])
'''
REGRESSION = '''\

    def test_last_order_is_exported(self):
        orders = list(range(1, 102))
        self.assertEqual(batches(orders)[-1], [101])
'''
EXACT = '''\

    def test_no_empty_batch(self):
        self.assertEqual(len(batches(list(range(100)))), 2)
'''
PROBE = '''\
set -eu
rows() {
    python3 -c "from export import batches; print(sum(map(len, batches(list(range($1))))))"
}
partial=$(rows 101) || exit 2
exact=$(rows 100) || exit 2
echo "101 orders in, $partial rows out"
echo "100 orders in, $exact rows out"

report() {
    echo "{\\"ac\\":\\"$1\\",\\"status\\":\\"$2\\",\\"level\\":\\"unit\\"}" >> "$FIXCTL_AC_LOG"
}
code=0
if [ "$partial" = 101 ]; then report AC-1 pass; else report AC-1 fail; code=1; fi
if [ "$exact" = 100 ]; then report AC-2 pass; else report AC-2 fail; code=2; fi
exit $code
'''
CRITERIA = {
    "items": [
        {"id": "AC-1", "kind": "defect", "level": "unit", "description": "101 orders export 101 rows"},
        {"id": "AC-2", "kind": "guard", "level": "unit", "description": "100 orders export 100 rows"},
    ]
}
REVIEWER = '''\
import json, sys
request = json.load(sys.stdin)
sys.path.insert(0, request["worktree"])
sys.dont_write_bytecode = True
from export import batches
findings = []
for n in (100, 1, 150, 151):
    got = batches(list(range(n)))
    if not all(got):
        findings.append(f"export.py: batches() with {n} orders returned {len(got)} batches and the last one is empty. "
                        f"A shop with exactly {n} orders gets an extra CSV file with no rows.")
print(json.dumps({"head": request["head"], "evidence": request["evidence"],
    "verdict": "changes_requested" if findings else "approve", "findings": findings[:1],
    "summary": "Called batches() with 1, 100, 150 and 151 orders. Looked for lost rows and empty batches."}))
'''
WRONG = "count = len(orders) // BATCH + 1"
RIGHT = "count = (len(orders) + BATCH - 1) // BATCH"


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        top = Path(tmp).resolve()
        root = top / "shop"
        root.mkdir()
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("FIXCTL_", "GIT_"))}
        env = dict(clean, PYTHONPATH=str(SOURCE), PYTHONDONTWRITEBYTECODE="1", GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_DATE="2026-12-01T09:00:00Z", GIT_COMMITTER_DATE="2026-12-01T09:00:00Z")
        for who in ("AUTHOR", "COMMITTER"):
            env |= {f"GIT_{who}_NAME": "Demo", f"GIT_{who}_EMAIL": "demo@example.com"}

        def tidy(text: str) -> str:
            return text.replace(str(root), SHOWN).replace(str(top), "/work").strip("\n")

        def git(*args: str, at: Path = root) -> str:
            return subprocess.run(["git", *args], cwd=at, env=env, check=True, capture_output=True, text=True).stdout.strip()

        def fixctl(*args: str) -> dict:
            began = time.monotonic()
            done = subprocess.run([sys.executable, "-m", "fixctl", *args], cwd=root, env=env, capture_output=True, text=True)
            if os.environ.get("TIMES"):
                print(f"{time.monotonic() - began:.1f}s", *args, file=sys.stderr)
            result = {"command": "fixctl " + " ".join(args), "exit": done.returncode}
            if done.returncode:
                return result | {"error": tidy(done.stderr)}
            return result | {"output": json.loads(tidy(done.stdout))}

        git("init", "-q", "-b", "main")
        (root / "export.py").write_text(EXPORT)
        (root / "test_export.py").write_text(TESTS)
        fixctl("init")
        config = root / ".fixctl.toml"
        config.write_text(config.read_text().replace('# test_command = "pytest -q"', 'test_command = "python3 -m unittest -q"'))
        git("add", "-A")
        git("commit", "-qm", "Export orders in batches of 50")
        reviewer = top / "reviewer.py"
        reviewer.write_text(REVIEWER)
        git("config", "--local", "fixctl.reviewer", f"{sys.executable} {reviewer}")

        ticket = root / ".fixctl/468"
        tree = root / ".fixctl/worktrees/468"
        repro = ticket / "artifacts/repro"
        states: dict[str, dict] = {}

        def look(name: str) -> dict:
            """What every command answers in this state. The refusals leave the ticket as it was."""
            now = fixctl("next", "468")
            assert now["exit"] == 0, now
            state = {"next": now, "publish": None if now["output"]["task"] == "publish" else fixctl("publish", "468")}
            probe = repro / "run.sh"
            text = probe.read_text()
            probe.write_text(text.replace('"$partial" = 101', '"$partial" -ge 100'))
            state["probe"] = fixctl("verify", "468")
            probe.write_text(text)
            source = tree / "export.py"
            text = source.read_text()
            source.write_text(text + "# one more tweak\n")
            state["dirty"] = fixctl("publish", "468")
            source.write_text(text)
            for key in ("publish", "probe", "dirty"):
                assert state[key] is None or state[key]["exit"] == 1, state[key]
            assert fixctl("next", "468")["output"] == now["output"]
            states[name] = state
            return state

        def commit(message: str, change) -> str:
            before = git("rev-parse", "HEAD", at=tree)
            change()
            git("commit", "-qam", message, at=tree)
            return git("diff", before, "HEAD", "--", "export.py", at=tree)

        def edit(name: str, old: str, new: str) -> None:
            path = tree / name
            text = path.read_text()
            assert old in text, old
            path.write_text(text.replace(old, new))

        started = fixctl("start", "468", "--offline", "--title", ISSUE)
        (repro / "run.sh").write_text(PROBE)
        (repro / "ac.json").write_text(json.dumps(CRITERIA, indent=2) + "\n")
        red = fixctl("verify", "468")
        assert red["output"]["task"] == "fix", red
        evidence = json.loads((ticket / "evidence.json").read_text())
        logs = {"base": (ticket / "artifacts" / evidence["base"]["run"] / "probe.log").read_text().strip()}

        def first() -> None:
            edit("export.py", "count = len(orders) // BATCH\n", WRONG + "\n")
            (tree / "test_export.py").write_text(TESTS + REGRESSION)

        def second() -> None:
            edit("export.py", WRONG, RIGHT)
            (tree / "test_export.py").write_text(TESTS + REGRESSION + EXACT)

        def comment() -> None:
            edit("export.py", "    count =", "    # Round up, so a partial batch is kept\n    count =")

        diffs = {}
        plan = [("wrong", "Export the last partial batch", first, "changes_requested"),
                ("right", "Round up without an empty batch", second, "approve"),
                ("comment", "Explain the rounding", comment, "approve")]
        for name, message, change, verdict in plan:
            diffs[name] = {"message": message, "diff": commit(message, change)}
            look(name)
            measured = fixctl("verify", "468")
            assert measured["output"]["task"] == "review", measured
            evidence = json.loads((ticket / "evidence.json").read_text())
            run = ticket / "artifacts" / evidence["fix"]["run"]
            logs[name] = (run / "probe.log").read_text().strip()
            look(f"{name}-measured")["verify"] = measured
            reviewed = fixctl("verify", "468", "--review")
            assert reviewed["output"]["verdict"] == verdict, reviewed
            state = look(f"{name}-reviewed")
            state["review"] = reviewed
            if verdict == "approve":
                state["preview"] = fixctl("publish", "468", "--dry-run")
                assert state["preview"]["exit"] == 0, state["preview"]
            if name == "right":
                files = {f: (ticket / f).read_text() for f in ("evidence.json", "review.json")}

    python = sorted((SOURCE / "fixctl").rglob("*.py"))
    recording = {
        "source": hashlib.sha256(b"".join(p.read_bytes() for p in python)).hexdigest(),
        "issue": ISSUE,
        "start": started,
        "red": red,
        "states": states,
        "diffs": diffs,
        "logs": logs,
        "files": {"run.sh": PROBE, "ac.json": json.dumps(CRITERIA, indent=2) + "\n", **files},
    }
    (SITE / "src/recording.json").write_text(json.dumps(recording, indent=1, ensure_ascii=False) + "\n")
    print(f"src/recording.json: {len(states)} states")


main()
