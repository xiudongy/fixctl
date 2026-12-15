"""A stopped ticket can request feedback without completing any delivery step."""

from pathlib import Path
from typing import Any

from fixctl.adapters.tracker import get_forge, resolve_gh_env
from fixctl.core.config import FixctlConfig
from fixctl.core.evidence import evidence_digest, proof_error
from fixctl.core.git_ops import changed_files, check_branch_drift, is_ancestor, run_git
from fixctl.core.models import Step, StopReason
from fixctl.core.render import render_partial_draft
from fixctl.core.scorecard import save_scorecard
from fixctl.core.seals import seals_enforced, verify_head_seal
from fixctl.core.state import TicketStore, utc_now


def review_draft(store: TicketStore, cfg: FixctlConfig, *, dry_run: bool) -> dict[str, Any]:
    """Serialize draft operations without modifying state, reviews or the published receipt."""
    with store.lock():
        state = store.read()
        reason = (state.stopped or {}).get("reason")
        if reason not in (StopReason.ARCHITECTURE_CHOICE, StopReason.PRODUCT_QUESTION):
            raise ValueError("Partial drafts require an architecture_choice or product_question STOP")
        if state.conclusion is not None or state.active_revision or store.path("published.json").exists():
            raise ValueError("Only an unpublished code ticket can request a partial draft")
        wt = Path(state.worktree)
        branch = state.branch
        head = state.head_sha
        if (
            not branch
            or branch in {cfg.default_branch, "main", "master"}
            or run_git(wt, "branch", "--show-current").stdout.strip() != branch
            or head == state.base_sha
            or not is_ancestor(wt, state.base_sha, head)
        ):
            raise ValueError("Expected the ticket branch with changes beyond its locked base")
        verified = state.passed_gate(Step.VERIFY, head=head)
        if not verified or verified.details.get("evidence_digest") != evidence_digest(store):
            raise ValueError("Current verification required for a partial draft")
        if error := proof_error(store, state, cfg):
            raise ValueError(error)
        if seals_enforced(cfg) and not verify_head_seal(state, head)[0]:
            raise ValueError("Current fixer seal required")
        title, body = render_partial_draft(store, state, cfg)
        receipt = dict(ticket=state.ticket, branch=branch, head_sha=head, reason=reason, label="Partly fixed")
        if dry_run:
            return {**receipt, "dry_run": True, "title": title, "body": body}
        remote = cfg.forge.provider != "local"
        drift = check_branch_drift(
            cfg.repo_root,
            state.base_sha,
            cfg.default_branch,
            changed_files(wt, state.base_sha, head),
            fetch=remote,
            fetch_env=resolve_gh_env(cfg) if remote else None,
            max_commits_behind=cfg.governance.drift_max_commits,
        )
        if drift["drifted"] or (
            remote and (not drift["fetched"] or drift["target_ref"] != f"origin/{cfg.default_branch}")
        ):
            raise ValueError("Cannot confirm current base for draft. Run fixctl drift --fetch")
        forge = get_forge(cfg)
        pr = forge.review_draft(wt, branch, head, cfg.default_branch, title, body)
        if not pr.draft or pr.state != "open" or not pr.url or pr.branch != branch:
            raise ValueError("Forge did not confirm an open draft on the ticket branch")
        result = {**receipt, "pr_url": pr.url, "pr_number": pr.number, "at": utc_now()}
        store.write_json("draft.json", result)
    save_scorecard(store)
    return result
