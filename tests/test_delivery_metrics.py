from pathlib import Path

from fixctl.core.models import StopReason
from fixctl.core.scorecard import aggregate_scorecards, build_scorecard
from fixctl.core.state import GateRecord, ReviewIssue, TicketStore, utc_now


def test_reopened_fix_and_pending_review_are_not_first_pass(tmp_path: Path):
    store = TicketStore("GH-42", tmp_path)
    with store.transaction() as st:
        st.facts["fix_reworks"] = 1
        st.gates.append(GateRecord("fix", True, "b", utc_now()))
        st.reviews.append(ReviewIssue("R1", "combined", 1, "b", "r.json", utc_now()))
    card = build_scorecard(store)
    assert card["rework_count"] == 1
    assert not card["first_round_pass"]


def test_stale_card_ignored_and_reports_do_not_write(tmp_path: Path):
    store = TicketStore("GH-42", tmp_path)
    with store.transaction() as st:
        st.stop(StopReason.DONE)
    store.write_json("scorecard.json", {"stopped_reason": None})
    assert aggregate_scorecards(tmp_path)[0]["stopped_reason"] == "done"
    assert store.read_json("scorecard.json") == {"stopped_reason": None}


def test_parallel_spans_and_optional_usage(tmp_path: Path):
    import json

    store = TicketStore("GH-42", tmp_path)
    with store.transaction() as st:
        st.created_at = "2026-10-01T00:00:00Z"
        st.facts["first_delivery"] = {"at": "2026-10-01T00:05:00Z", "reworks": 0, "first_round_pass": True}
        st.facts["fix_reworks"] = 2
    assert build_scorecard(store)["usage"] is None

    def write(name, events):
        store.path(name).write_text(
            "broken\n" + "\n".join(json.dumps({"ticket": store.ticket, **e}) for e in events)
        )

    write(
        "timing.jsonl",
        [
            {"id": "a"},
            {"id": "a", "start": "2026-10-01T00:00:01Z", "seconds": 8, "name": "ci", "argv": "private"},
            {"id": "b", "start": "2026-10-01T00:00:03Z", "seconds": 6, "name": "review"},
            {"id": "c", "start": "bad", "seconds": -6},
        ],
    )
    event = {"id": "req", "input": 101000, "cached": 90000, "output": 5, "role": "builder"}
    write("usage.jsonl", [{"id": "req"}, event, event, {**event, "id": "2", "ticket": "other"}])
    card = build_scorecard(store, timeline=True)
    assert card["engineering_seconds"] == 300
    assert card["first_round_pass"] and card["rework_count"] == 2
    assert card["observed_seconds"] == 8
    assert card["usage"]["uncached_input"] == 11000
    assert card["usage"]["by_role"] == {"builder": 101005}
    assert "private" not in str(card)
    assert "timeline" not in build_scorecard(store)


def test_latest_by_creation_and_no_report_failure(tmp_path: Path):
    from fixctl.core.scorecard import reporting_transaction

    for i in (2, 1):
        store = TicketStore(f"GH-{i}", tmp_path)
        with reporting_transaction(store) as st:
            st.created_at = f"2026-01-0{i}T00:00:00Z"
            store.path("scorecard.json").mkdir()
            st.stop(StopReason.BLOCKED)
        assert store.read().stopped
    assert [r["ticket"] for r in aggregate_scorecards(tmp_path, last=1)] == ["GH-2"]


def test_legacy_revision_keeps_original_publish_time(tmp_path: Path):
    from fixctl.core.config import FixctlConfig
    from fixctl.core.engine import run_done_gate
    from fixctl.core.models import Step

    store = TicketStore("GH-1", tmp_path)
    with store.transaction() as state:
        state.created_at = "2026-01-01T00:00:00Z"
        state.head_sha = "b"
        state.gates.extend(
            [
                GateRecord("publish", True, "a", "2026-01-01T00:05:00Z"),
                GateRecord("fix", True, "b", utc_now()),
            ]
        )
        state.active_revision = {"effective_track": "lite"}
    for name in ("pr_body.md", "issue_comment.md"):
        store.path("render").mkdir(exist_ok=True)
        store.path("render/" + name).write_text("ok")
    store.write_json("published.json", {"head_sha": "b"})
    # A legacy flag may not waive current evidence. The historical timestamp remains reportable.
    assert not run_done_gate(store, Step.PUBLISH, FixctlConfig(repo_root=tmp_path)).passed
    assert build_scorecard(store)["engineering_seconds"] == 300


def test_cohorts_do_not_mix_schedules_or_hide_unfinished():
    from fixctl.core.scorecard import cohorts

    rows = [
        {"tier": "T1", "cost": "expensive", "verifier": "worktree", "engineering_seconds": n}
        for n in (10, 30, None)
    ]
    rows.append({**rows[0], "cost": "fast", "engineering_seconds": 90})
    trial, control = cohorts(rows)
    assert trial["total"] == 3 and trial["completed"] == 2 and trial["p50_seconds"] == 20
    assert control["p90_seconds"] == 90
