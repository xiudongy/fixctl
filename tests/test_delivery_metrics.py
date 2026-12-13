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
            {"id": "a", "start": "2026-10-01T00:00:01Z", "seconds": 8, "name": "ci", "argv": "private"},
            {"id": "b", "start": "2026-10-01T00:00:03Z", "seconds": 6, "name": "review"},
            {"id": "c", "start": "bad", "seconds": -6},
        ],
    )
    event = {"id": "req", "input": 101000, "cached": 90000, "output": 5, "role": "builder"}
    write("usage.jsonl", [event, event, {**event, "id": "2", "ticket": "other"}])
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
