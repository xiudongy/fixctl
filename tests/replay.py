"""Read legacy observations only. Never import a previous approval or execute ticket contents."""

import json
import sys
from pathlib import Path

from fixctl.proof import check_row
from fixctl.store import read


def replay(path: Path) -> dict:
    acs = read(path / "ac.json")["items"]
    proof = read(path / "verify.json")
    gaps = {}
    for ac in acs:
        for side in ("base", "fix"):
            record = proof[side]
            try:
                check_row(
                    ac,
                    record["acs"].get(ac["id"], {}),
                    side,
                    path / "logs" / f"{record.get('lifecycle', {}).get('run_id')}-{side}",
                )
            except (ValueError, OSError) as exc:
                gaps.setdefault(ac["id"], []).append(str(exc))
    return dict(
        ticket=path.name, matched=len(acs) - len(gaps), total=len(acs), gaps=gaps, approval_imported=False
    )


if __name__ == "__main__":
    print(json.dumps([replay(Path(p)) for p in sys.argv[1:]], indent=2))
