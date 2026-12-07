"""Safe, opt-in auto-merge and issue-closing policy with strict epistemic circuit breakers."""

from __future__ import annotations

import time

from fixctl.adapters.protocols import CiReport, ForgeAdapter
from fixctl.core.config import FixctlConfig
from fixctl.core.label import LabelReport, item_hash_id
from fixctl.core.models import TIER_RANK, Tier, Verdict
from fixctl.core.state import TicketState, TicketStore

CI_PENDING_NV_ID = item_hash_id("NV", "CI checks still pending on current head")
PREEXISTING_NV_PREFIX = "pre-existing failure on base and head:"


def blocking_unaccepted_items(report: LabelReport, *, ignore_ci_pending: bool = False) -> list[str]:
    """Return unaccepted blockers that should prevent automated PR merge / `Closes #N` linking.

    Pre-existing failures proven to fail identically on base (`related.passed == True`, 0 new regressions)
    stay transparently listed in the PR report without falsely blocking auto-merge on repos with known
    baseline test failures. All open points (`OP-*`), proof/injected/unproven gaps, and unverified suites
    remain hard blockers.
    """
    out: list[str] = []
    for item in report.unaccepted_blockers:
        if ignore_ci_pending and item == CI_PENDING_NV_ID:
            continue
        nv_text = report.not_verified.get(item, "")
        if nv_text.startswith(PREEXISTING_NV_PREFIX):
            continue
        out.append(item)
    return out


def evaluate_auto_merge_eligibility(
    store: TicketStore,
    state: TicketState,
    report: LabelReport,
    cfg: FixctlConfig,
    *,
    no_auto_merge: bool = False,
    allow_drift: bool = False,
) -> tuple[bool, str]:
    """Return `(eligible, reason)` for automated PR merge/auto-merge enablement.

    Strict circuit breakers ensure auto-merge NEVER fires for:
    - disabled config (`forge.auto_merge == 'off'`) or `--no-auto-merge`
    - `--allow-drift` overrides
    - T0 tickets or tiers exceeding `forge.auto_merge_max_tier`
    - waived gates, failed/incomplete local criteria, injected/unproven/proof-level gaps,
      or any unaccepted non-CI blockers
    - failed CI on current head
    """
    if no_auto_merge:
        return False, "disabled by --no-auto-merge"
    if allow_drift:
        return False, "disabled when --allow-drift is used"
    if cfg.forge.auto_merge == "off":
        return False, "forge.auto_merge is off"
    if state.tier == Tier.T0:
        return False, "T0 ticket has no PR to merge"

    max_tier = Tier(cfg.forge.auto_merge_max_tier)
    if TIER_RANK[state.tier] > TIER_RANK[max_tier]:
        return False, f"tier {state.tier.value} exceeds forge.auto_merge_max_tier ({max_tier.value})"

    if report.waived_gates:
        return False, f"waived gate(s) present: {', '.join(report.waived_gates)}"

    required_local = (
        "c1_same_repro_base_and_fix",
        "c2_every_ac_expected",
        "c3_related_tests_green",
        "c5_review_settled",
    )
    missing_criteria = [k for k in required_local if not report.criteria.get(k, False)]
    if missing_criteria:
        return False, f"required criteria not met: {', '.join(missing_criteria)}"

    ci = store.read_json("ci.json")
    if ci and ci.get("head_sha") == state.head_sha and ci.get("status") == "fail":
        return False, "CI checks failed on current head"

    non_ci_blockers = blocking_unaccepted_items(report, ignore_ci_pending=True)
    if non_ci_blockers:
        return False, f"unaccepted blocker(s) remain: {', '.join(non_ci_blockers)}"

    # Allow `"Fixed"` unconditionally; allow `"Partly fixed"` ONLY if `c4_ci_green` (CI pending)
    # was the sole reason the label was downgraded before CI finished.
    if report.label != "Fixed":
        ci_only_downgrade = (
            report.label == "Partly fixed"
            and not report.criteria.get("c4_ci_green", True)
            and all(report.criteria.get(k, False) for k in required_local)
            and all(r.met for r in report.ac_rows if not r.ac.withdrawn)
            and not any(r.ac.injected or r.ac.unproven for r in report.ac_rows if not r.ac.withdrawn)
        )
        if not ci_only_downgrade:
            return False, f"verdict label is {report.label!r} (auto-merge requires 'Fixed')"

    return True, "eligible"


def evaluate_t0_issue_close(
    state: TicketState,
    cfg: FixctlConfig,
    *,
    no_auto_merge: bool = False,
) -> tuple[bool, str, str]:
    """Return `(should_close, reason_for_tracker, detail)` for T0 non-code ticket conclusions."""
    if state.tier != Tier.T0:
        return False, "", "not a T0 ticket"
    if no_auto_merge:
        return False, "", "disabled by --no-auto-merge"
    mode = cfg.tracker.close_t0_issue
    if mode == "off":
        return False, "", "tracker.close_t0_issue is off"
    if mode == "fixed_on_main":
        if state.conclusion == Verdict.FIXED_ON_MAIN:
            return True, "completed", "T0 fixed_on_main"
        conc = state.conclusion.value if state.conclusion else "none"
        return False, "", f"T0 conclusion {conc!r} not covered by close_t0_issue=fixed_on_main"
    # mode == "all"
    close_reason = "completed" if state.conclusion == Verdict.FIXED_ON_MAIN else "not planned"
    conc = state.conclusion.value if state.conclusion else "closed"
    return True, close_reason, f"T0 {conc}"


def wait_for_ci(
    forge: ForgeAdapter,
    head_sha: str,
    *,
    initial: CiReport,
    timeout_seconds: int,
    poll_interval: float = 10.0,
) -> CiReport:
    """Poll `forge.read_ci` until CI leaves `pending` or `timeout_seconds` elapses."""
    current = initial
    if current.status != "pending" or timeout_seconds <= 0:
        return current
    deadline = time.monotonic() + float(timeout_seconds)
    while current.status == "pending":
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval, remaining))
        current = forge.read_ci(head_sha)
    return current
