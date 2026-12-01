"""Pure domain rules for late measuring-cup calibration findings."""
from datetime import datetime, timezone

import pytest

from src.domain import calibration as calib
from src.domain.contract import MIN_REVIEW_ITEMS


UTC = timezone.utc
WINDOW_START = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
WINDOW_END = datetime(2026, 11, 1, 16, 0, tzinfo=UTC)
CUP = "cup-A"


def row(oid, observed, cup=CUP, at=None):
    return {
        "id": oid, "mesh_area_cm2": 500.0, "residue_pct": 10.0, "dry_minutes": 12.0,
        "strip_ml": 100.0 if observed else 0.0, "observed": observed,
        "cup_id": cup, "observed_at": at or datetime(2026, 11, 1, 10, 0, tzinfo=UTC),
    }


def test_trace_matches_cup_and_usage_window_only():
    inside = row("in-1", 1)
    other_cup = row("cup-2", 1, cup="cup-B")
    outside = row("time-2", 1, at=datetime(2026, 11, 2, 10, 0, tzinfo=UTC))
    boundary_start = row("edge-start", 1, at=WINDOW_START)
    boundary_end = row("edge-end", 1, at=WINDOW_END)
    missing_trace = {**row("no-cup", 1), "cup_id": None, "observed_at": None}
    rows = [inside, other_cup, outside, boundary_start, boundary_end, missing_trace]

    traced = calib.trace_rows(rows, CUP, WINDOW_START, WINDOW_END)
    assert {r["id"] for r in traced} == {"in-1", "edge-start", "edge-end"}


def test_split_impact_separates_training_from_hold_for_review():
    traced = [row("t1", 1), row("t2", 1), row("h1", 0), row("h2", 0)]
    training, hold = calib.split_impact(traced)
    assert {r["id"] for r in training} == {"t1", "t2"}
    assert {r["id"] for r in hold} == {"h1", "h2"}


def test_assess_impact_training_when_completed_sample_misread():
    rows = [row("t1", 1), row("h1", 0)]
    summary = calib.assess_impact(rows, CUP, WINDOW_START, WINDOW_END)
    assert summary["impact"] == "training"
    assert summary["training_ids"] == ["t1"]
    assert summary["hold_for_review_ids"] == ["h1"]
    assert summary["traced_count"] == 2


def test_assess_impact_hold_for_review_when_only_pending_screens_touched():
    rows = [row("h1", 0), row("h2", 0)]
    summary = calib.assess_impact(rows, CUP, WINDOW_START, WINDOW_END)
    assert summary["impact"] == "hold_for_review"
    assert summary["training_count"] == 0
    assert summary["hold_for_review_count"] == 2


def test_assess_impact_none_when_cup_unused_in_window():
    rows = [row("h1", 0, cup="cup-B")]
    summary = calib.assess_impact(rows, CUP, WINDOW_START, WINDOW_END)
    assert summary["impact"] == "none"
    assert summary["traced_count"] == 0


def test_exclude_rows_drops_only_misread_identifiers():
    rows = [row("keep-1", 1), row("drop-1", 0), row("keep-2", 0)]
    clean = calib.exclude_rows(rows, {"drop-1"})
    assert [r["id"] for r in clean] == ["keep-1", "keep-2"]


def _report(records):
    return {"artifact": {"columns": list(records[0]), "records": records}}


def _rec(oid, review):
    return {"id": oid, "predicted_strip_ml": 12.0, "p90_strip_ml": 14.0,
            "bath_action": "combine_standard_batch", "prepared_strip_ml": 15, "review": review}


def test_training_impact_always_stops_handoff():
    report = _report([_rec("a", True), _rec("b", False)])
    status = calib.handoff_status(report, "training", {"a"})
    assert status["status"] == "stopped"
    assert status["reason"] == "misread_entered_training"
    assert status["review_gate"] is None


def test_hold_for_review_keeps_forecast_when_eight_or_more_review_items_remain():
    records = [_rec(f"r{i}", True) for i in range(9)] + [_rec("routine-1", False)]
    report = _report(records)
    # Quarantine one hold-for-review item; eight survive the original threshold.
    status = calib.handoff_status(report, "hold_for_review", {"r0"})
    assert status["status"] == "released_with_quarantine"
    assert status["review_gate"]["review_remaining"] == 8
    assert status["review_gate"]["review_removed"] == 1
    assert status["review_gate"]["review_original"] == 9
    assert status["review_gate"]["review_gate_met"] is True
    assert status["review_gate"]["min_review_items"] == MIN_REVIEW_ITEMS


def test_hold_for_review_stops_when_fewer_than_eight_review_items_remain():
    records = [_rec(f"r{i}", True) for i in range(8)]
    report = _report(records)
    # Removing two leaves six, below the required eight hold-for-review items.
    status = calib.handoff_status(report, "hold_for_review", {"r0", "r1"})
    assert status["status"] == "stopped"
    assert status["reason"] == "insufficient_hold_for_review"
    assert status["review_gate"]["review_remaining"] == 6
    assert status["review_gate"]["review_gate_met"] is False


def test_exactly_eight_surviving_review_items_pass_the_gate():
    records = [_rec(f"r{i}", True) for i in range(10)]
    report = _report(records)
    status = calib.handoff_status(report, "hold_for_review", {"r8", "r9"})
    assert status["status"] == "released_with_quarantine"
    assert status["review_gate"]["review_remaining"] == 8


def test_unaffected_run_stays_released():
    report = _report([_rec("a", False)])
    status = calib.handoff_status(report, "none", set())
    assert status["status"] == "released"
    assert status["reason"] == "unaffected"


def test_filtered_records_remove_quarantined_and_keep_original_values():
    records = [_rec("a", True), _rec("b", True), _rec("c", False)]
    report = _report(records)
    surviving = calib.filtered_records(report, {"b"})
    assert [r["id"] for r in surviving] == ["a", "c"]
    # Original forecast values are retained untouched for the kept items.
    assert surviving[0]["predicted_strip_ml"] == 12.0


def test_iso8601_string_timestamps_are_accepted():
    rows = [row("h1", 0, at=datetime(2026, 11, 1, 9, 0, tzinfo=UTC))]
    rows[0]["observed_at"] = rows[0]["observed_at"].isoformat()
    traced = calib.trace_rows(rows, CUP, WINDOW_START.isoformat(), WINDOW_END.isoformat())
    assert [r["id"] for r in traced] == ["h1"]


def test_reading_in_window_rejects_naive_mismatch_safely():
    # A missing timestamp can never be attributed to a misread cup.
    row_no_time = {**row("x", 1), "observed_at": None}
    assert calib.reading_in_window(row_no_time, CUP, WINDOW_START, WINDOW_END) is False


@pytest.mark.parametrize(
    "impact,expected",
    [("training", "stopped"), ("hold_for_review", "released_with_quarantine"), ("none", "released")],
)
def test_status_mapping_is_exhaustive(impact, expected):
    report = _report([_rec(f"r{i}", True) for i in range(12)])
    quarantined = {"r0"} if impact != "none" else set()
    assert calib.handoff_status(report, impact, quarantined)["status"] == expected
