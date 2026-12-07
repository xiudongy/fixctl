"""Comprehensive tests for opt-in auto-merge, Closes #N linking, T0 auto-close, and safety circuit breakers."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from fixctl.adapters.protocols import CiReport, PullRequestInfo
from fixctl.adapters.tracker import GitHubForge, GitHubTracker
from fixctl.cli import main
from fixctl.core.config import FixctlConfig, ForgeConfig, TrackerConfig, load_config, render_config_toml
from fixctl.core.engine import compute_next
from fixctl.core.git_ops import current_head
from fixctl.core.label import compute_label
from fixctl.core.models import Tier, Verdict
from fixctl.core.publish import (
    evaluate_auto_merge_eligibility,
    evaluate_t0_issue_close,
    wait_for_ci,
)
from fixctl.core.render import render_ticket_outputs
from fixctl.core.state import TicketStore
from tests.conftest import git


def _run_to_verified(repo: Path, ticket: str, *, auto_merge: str = "off", max_tier: str = "T1") -> TicketStore:
    if not (repo / ".fixctl.toml").is_file():
        assert main(["--repo", str(repo), "init"]) == 0
    cfg_path = repo / ".fixctl.toml"
    txt = cfg_path.read_text(encoding="utf-8")
    txt = txt.replace('provider = "github"', 'provider = "local"')
    txt = re.sub(r'auto_merge = "[^"]*"[^\n]*', f'auto_merge = "{auto_merge}"', txt)
    if f'auto_merge_max_tier = "{max_tier}"' not in txt and max_tier != "T1":
        txt = txt.replace(
            f'auto_merge = "{auto_merge}"',
            f'auto_merge = "{auto_merge}"\nauto_merge_max_tier = "{max_tier}"',
        )
    cfg_path.write_text(txt, encoding="utf-8")

    assert main(["--repo", str(repo), "intake", ticket, "--offline", "--title", f"Fix {ticket}"]) == 0
    cfg = load_config(repo)
    store = TicketStore(ticket, cfg.tickets_root)
    base_sha = store.read().base_sha

    store.write_json("ac.json", {"items": [{"id": "AC-1", "kind": "defect", "level": "unit", "description": "clamp"}]})
    store.path("repro").mkdir(parents=True, exist_ok=True)
    store.path("repro/run.sh").write_text(
        "#!/usr/bin/env bash\n"
        "if python3 -c 'from src.calc import add_discount; assert add_discount(10, 50) == 0'; then\n"
        '  echo \'{"ac":"AC-1","status":"pass","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        "  exit 0\n"
        "else\n"
        '  echo \'{"ac":"AC-1","status":"fail","level":"unit"}\' > "$FIXCTL_AC_LOG"\n'
        "  exit 1\n"
        "fi\n",
        encoding="utf-8",
    )
    assert main(["--repo", str(repo), "verify", ticket, "--side", "base"]) == 0
    assert main(["--repo", str(repo), "done", ticket, "repro"]) == 0

    store.write_json(
        "diagnosis.json",
        {
            "base_sha": base_sha,
            "first_wrong_decision": {"file": "src/calc.py", "line": 3, "sha": base_sha, "why": "missing clamp"},
            "affected_acs": ["AC-1"],
            "evidence": ["src/calc.py:3"],
        },
    )
    assert main(["--repo", str(repo), "done", ticket, "diagnose"]) == 0
    store.write_json(
        "scope.json",
        {"hits": [], "fix_plan": [{"file": "src/calc.py", "line": 3, "sha": base_sha, "change": "clamp"}]},
    )
    compute_next(store, cfg)
    store.write_json("review-P1-plan.json", {"review_id": "P1-plan", "kind": "plan", "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", ticket, "scope"]) == 0

    wt = Path(store.read().worktree)
    (wt / "src/calc.py").write_text(
        "def add_discount(subtotal: int, discount: int) -> int:\n"
        "    return max(0, subtotal - discount)\n\n"
        "def compute_tax(amount: int, rate_pct: int) -> int:\n"
        "    return (amount * rate_pct) // 100\n",
        encoding="utf-8",
    )
    git(wt, "add", "src/calc.py")
    git(wt, "commit", "-m", "fix: clamp")
    head = current_head(wt)
    assert main(["--repo", str(repo), "risk", ticket]) == 0
    assert main(["--repo", str(repo), "related", ticket]) == 0
    assert main(["--repo", str(repo), "done", ticket, "fix"]) == 0
    compute_next(store, cfg)
    store.write_json("review-R1-attack.json", {"review_id": "R1-attack", "kind": "attack", "head": head, "verdict": "approve", "findings": []})
    store.write_json("review-R1-tests.json", {"review_id": "R1-tests", "kind": "tests", "head": head, "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", ticket, "review"]) == 0
    assert main(["--repo", str(repo), "verify", ticket]) == 0
    return store


def test_config_validation_and_roundtrip_auto_merge_fields(tmp_path: Path) -> None:
    cfg = FixctlConfig(
        repo_root=tmp_path,
        project_name="demo",
        tracker=TrackerConfig(provider="github", repo="o/r", close_issue_on_merge=False, close_t0_issue="fixed_on_main"),
        forge=ForgeConfig(
            provider="github",
            repo="o/r",
            draft_pr=False,
            auto_merge="github-auto",
            merge_method="rebase",
            delete_branch_on_merge=False,
            auto_merge_max_tier="T2",
            auto_merge_require_ci=False,
        ),
    )
    rendered = render_config_toml(cfg)
    (tmp_path / ".fixctl.toml").write_text(rendered, encoding="utf-8")
    loaded = load_config(tmp_path)
    assert loaded.tracker.close_issue_on_merge is False
    assert loaded.tracker.close_t0_issue == "fixed_on_main"
    assert loaded.forge.auto_merge == "github-auto"
    assert loaded.forge.merge_method == "rebase"
    assert loaded.forge.delete_branch_on_merge is False
    assert loaded.forge.auto_merge_max_tier == "T2"
    assert loaded.forge.auto_merge_require_ci is False

    # Invalid enum values must fail loudly
    (tmp_path / ".fixctl.toml").write_text(
        rendered.replace('auto_merge = "github-auto"', 'auto_merge = "yolo"'), encoding="utf-8"
    )
    with pytest.raises(ValueError, match=r"forge\.auto_merge"):
        load_config(tmp_path)


def test_render_closes_issue_only_when_github_and_honestly_fixed(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    store = _run_to_verified(repo, "GH-901")
    cfg = load_config(repo)
    gh_cfg = FixctlConfig(
        repo_root=cfg.repo_root,
        project_name=cfg.project_name,
        packages=cfg.packages,
        tracker=TrackerConfig(provider="github", repo="acme/app", close_issue_on_merge=True),
        forge=ForgeConfig(provider="github", repo="acme/app"),
    )

    # 1. Honestly Fixed -> emits `Closes #901`
    m_fixed = render_ticket_outputs(store, gh_cfg)
    assert m_fixed["closes_issue"] == "#901"
    assert "Closes #901" in store.path("render/pr_body.md").read_text(encoding="utf-8")

    # 2. If close_issue_on_merge = False -> does NOT emit `Closes #901`
    gh_off = FixctlConfig(
        repo_root=cfg.repo_root,
        project_name=cfg.project_name,
        packages=cfg.packages,
        tracker=TrackerConfig(provider="github", repo="acme/app", close_issue_on_merge=False),
        forge=gh_cfg.forge,
    )
    m_off = render_ticket_outputs(store, gh_off)
    assert m_off["closes_issue"] == ""
    assert "Closes #901" not in store.path("render/pr_body.md").read_text(encoding="utf-8")

    # 3. If unaccepted open point exists -> does NOT emit `Closes #901`!
    store.write_json("summary.json", {"open_points": ["Follow-up needed"]})
    m_blocked = render_ticket_outputs(store, gh_cfg)
    assert m_blocked["closes_issue"] == ""
    assert "Closes #901" not in store.path("render/pr_body.md").read_text(encoding="utf-8")


def test_auto_merge_modes_and_circuit_breakers_end_to_end(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    # 1. Mode `merge` on eligible T1 ticket merges PR and closes local issue!
    store = _run_to_verified(repo, "GH-902", auto_merge="merge")
    assert main(["--repo", str(repo), "publish", "GH-902"]) == 0
    pub = store.read_json("published.json")
    assert pub["merge_status"] == "merged"
    assert pub["merged"] is True
    assert pub["issue_closed"] is True
    assert pub["issue_close_reason"] == "completed"
    assert store.path("render/closed-issue.json").is_file()

    # 2. Mode `github-auto` enables native auto-merge without premature issue close
    store_auto = _run_to_verified(repo, "GH-903", auto_merge="github-auto")
    assert main(["--repo", str(repo), "publish", "GH-903"]) == 0
    pub_auto = store_auto.read_json("published.json")
    assert pub_auto["merge_status"] == "auto_merge_enabled"
    assert pub_auto["merged"] is False
    assert pub_auto["issue_closed"] is False

    # 3. `--no-auto-merge` single-run brake overrides forge.auto_merge
    store_brake = _run_to_verified(repo, "GH-904", auto_merge="merge")
    assert main(["--repo", str(repo), "publish", "GH-904", "--no-auto-merge"]) == 0
    pub_brake = store_brake.read_json("published.json")
    assert pub_brake["merge_status"] == "skipped_policy"
    assert pub_brake["merged"] is False
    assert pub_brake["issue_closed"] is False


def test_auto_merge_circuit_breakers_block_high_tier_waiver_proof_gap_and_ci_fail(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    store = _run_to_verified(repo, "GH-905", auto_merge="merge", max_tier="T1")
    cfg = load_config(repo)

    # Baseline T1 Fixed -> eligible
    st = store.read()
    ok, _ = evaluate_auto_merge_eligibility(store, st, compute_label(store, st), cfg)
    assert ok is True

    # 1. Tier exceeds auto_merge_max_tier (T2 > T1) -> BLOCKED
    with store.transaction() as s:
        s.tier = Tier.T2
    st_t2 = store.read()
    ok_t2, reason_t2 = evaluate_auto_merge_eligibility(store, st_t2, compute_label(store, st_t2), cfg)
    assert ok_t2 is False
    assert "exceeds" in reason_t2

    # 2. Restored to T1, but `--allow-drift` used -> BLOCKED
    with store.transaction() as s:
        s.tier = Tier.T1
    st = store.read()
    ok_drift, reason_drift = evaluate_auto_merge_eligibility(
        store, st, compute_label(store, st), cfg, allow_drift=True
    )
    assert ok_drift is False
    assert "--allow-drift" in reason_drift

    # 3. Waived gate present -> BLOCKED
    with store.transaction() as s:
        s.waivers.append({"gate": "review", "head_sha": s.head_sha, "reason": "r", "author": "alice"})
    st_w = store.read()
    ok_w, reason_w = evaluate_auto_merge_eligibility(store, st_w, compute_label(store, st_w), cfg)
    assert ok_w is False
    assert "waived" in reason_w

    # 4. CI failed on current head -> BLOCKED
    with store.transaction() as s:
        s.waivers = []
    store.write_json("ci.json", {"head_sha": st.head_sha, "status": "fail", "checks": []})
    st_ci = store.read()
    ok_ci, reason_ci = evaluate_auto_merge_eligibility(store, st_ci, compute_label(store, st_ci), cfg)
    assert ok_ci is False
    assert "CI" in reason_ci

    # 5. CI pending on current head -> STILL eligible for `github-auto` (GitHub waits for CI!)
    store.write_json("ci.json", {"head_sha": st.head_sha, "status": "pending", "checks": []})
    st_pend = store.read()
    ok_pend, _ = evaluate_auto_merge_eligibility(store, st_pend, compute_label(store, st_pend), cfg)
    assert ok_pend is True

    # 6. Unaccepted proof_level gap (`Unit verified`) -> BLOCKED
    store.write_json("ci.json", {"head_sha": st.head_sha, "status": "pass", "checks": []})
    store.write_json(
        "ac.json",
        {"items": [{"id": "AC-1", "kind": "defect", "level": "unit", "required_level": "e2e", "description": "e2e"}]},
    )
    st_gap = store.read()
    ok_gap, reason_gap = evaluate_auto_merge_eligibility(store, st_gap, compute_label(store, st_gap), cfg)
    assert ok_gap is False
    assert "proof_level" in reason_gap


def test_t0_issue_auto_close_modes(python_bug_repo: Path) -> None:
    repo = python_bug_repo
    assert main(["--repo", str(repo), "init"]) == 0
    cfg_path = repo / ".fixctl.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8")
        .replace('provider = "github"', 'provider = "local"')
        .replace('repo = ""\n\n[forge]', 'repo = ""\nclose_t0_issue = "fixed_on_main"\n\n[forge]'),
        encoding="utf-8",
    )

    # 1. T0 fixed_on_main closes with reason="completed"
    assert main(["--repo", str(repo), "intake", "GH-906", "--offline", "--t0", "fixed_on_main", "--title", "Already fixed"]) == 0
    cfg = load_config(repo)
    store = TicketStore("GH-906", cfg.tickets_root)
    store.write_json("conclusion.json", {"fixed_by_sha": store.read().base_sha})
    assert main(["--repo", str(repo), "done", "GH-906", "repro"]) == 0
    compute_next(store, cfg)
    store.write_json("review-R1-conclusion.json", {"review_id": "R1-conclusion", "kind": "conclusion", "verdict": "approve", "findings": []})
    assert main(["--repo", str(repo), "done", "GH-906", "review"]) == 0
    assert main(["--repo", str(repo), "publish", "GH-906"]) == 0
    pub = store.read_json("published.json")
    assert pub["issue_closed"] is True
    assert pub["issue_close_reason"] == "completed"
    assert store.read_json("render/closed-issue.json")["reason"] == "completed"

    # 2. Policy check for `by_design` under `fixed_on_main` vs `all`
    with store.transaction() as st:
        st.conclusion = Verdict.BY_DESIGN
    st_bd = store.read()
    assert evaluate_t0_issue_close(st_bd, cfg)[0] is False
    cfg_all = FixctlConfig(
        repo_root=cfg.repo_root,
        tracker=TrackerConfig(provider="local", close_t0_issue="all"),
    )
    should_close, reason, _ = evaluate_t0_issue_close(st_bd, cfg_all)
    assert should_close is True
    assert reason == "not planned"


def test_wait_for_ci_and_github_adapter_cli_args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    class FakeProc:
        def __init__(self, rc: int = 0, out: str = "") -> None:
            self.returncode = rc
            self.stdout = out
            self.stderr = ""

    def fake_run_gh(args: list[str], cwd: Path, timeout: float = 30.0) -> FakeProc:
        _ = (cwd, timeout)
        calls.append(args)
        return FakeProc(0, "ok")

    monkeypatch.setattr("fixctl.adapters.tracker._run_gh", fake_run_gh)
    cfg = FixctlConfig(
        repo_root=tmp_path,
        tracker=TrackerConfig(provider="github", repo="acme/app"),
        forge=ForgeConfig(provider="github", repo="acme/app"),
    )
    forge = GitHubForge(cfg)
    tracker = GitHubTracker(cfg)

    forge.mark_pr_ready(42)
    m_auto = forge.merge_pr(42, method="squash", delete_branch=True, auto=True)
    m_now = forge.merge_pr(42, method="rebase", delete_branch=False, auto=False)
    tracker.close_issue("GH-42", reason="not planned")

    assert m_auto.action == "auto_merge_enabled" and m_auto.merged is False
    assert m_now.action == "merged" and m_now.merged is True
    assert calls[0] == ["pr", "ready", "42", "-R", "acme/app"]
    assert calls[1] == ["pr", "merge", "42", "-R", "acme/app", "--squash", "--delete-branch", "--auto"]
    assert calls[2] == ["pr", "merge", "42", "-R", "acme/app", "--rebase"]
    assert calls[3] == ["issue", "close", "42", "-R", "acme/app", "--reason", "not planned"]

    # `wait_for_ci` transitions from pending -> pass without sleeping long when poll_interval is tiny
    class PollForge:
        def __init__(self) -> None:
            self.n = 0

        def push_branch(self, worktree: Path, branch: str) -> None:
            return None

        def current_pr(self, branch: str) -> PullRequestInfo | None:
            return None

        def create_or_update_pr(
            self, branch: str, base: str, title: str, body: str, *, draft: bool = True
        ) -> PullRequestInfo:
            return PullRequestInfo(number=1, url="", branch=branch, draft=draft)

        def mark_pr_ready(self, pr_number: int) -> None:
            return None

        def merge_pr(self, pr_number: int, *, method: str = "squash", delete_branch: bool = True, auto: bool = False):
            raise NotImplementedError

        def read_ci(self, head_sha: str) -> CiReport:
            self.n += 1
            return CiReport(head_sha=head_sha, status="pass" if self.n >= 2 else "pending")

    pf = PollForge()
    res = wait_for_ci(pf, "abc123", initial=CiReport(head_sha="abc123", status="pending"), timeout_seconds=5, poll_interval=0.01)
    assert res.status == "pass"
    assert pf.n == 2
