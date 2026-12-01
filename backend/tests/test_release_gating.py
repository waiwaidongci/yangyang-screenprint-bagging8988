"""Release gating: stopped handoffs are withheld; quarantined rows are filtered."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from src.errors import Problem
from src.models import calibration as calib_model
from src.models import reviews as reviews_model
from src.models import runs as runs_model
from src.services import exports


UTC = timezone.utc


def record(oid, review):
    return {"id": oid, "predicted_strip_ml": 12.0, "p90_strip_ml": 14.0,
            "bath_action": "combine_standard_batch", "prepared_strip_ml": 15, "review": review}


def make_report(records):
    return {"dataset_sha256": "0" * 64,
            "handoff": {"action": "portion_screen_reclaim_bath", "review_ids": []},
            "diagnostics": {"members": 24},
            "artifact": {"columns": list(records[0]), "records": records}}


class FakePool:
    def __init__(self):
        self.conn = object()

    def connection(self):
        outer = self

        class _CM:
            def __enter__(self):
                return outer.conn

            def __exit__(self, *exc):
                return False

        return _CM()


@pytest.fixture()
def context(monkeypatch):
    run_id = uuid4()
    dataset_id = uuid4()
    state = {"quarantine": {}, "records": [record(f"r{i}", i < 9) for i in range(10)]
             + [record("routine-1", False)]}
    monkeypatch.setattr(exports, "pool", FakePool())
    monkeypatch.setattr(runs_model, "retrieve",
                        lambda conn, rid, lock=False: {
                            "id": run_id, "dataset_id": dataset_id, "state": "succeeded",
                            "report": make_report(state["records"])})
    monkeypatch.setattr(reviews_model, "retrieve",
                        lambda conn, rid: {"run_id": rid, "verdict": "approve", "note": "ok",
                                           "reviewer": "rev", "created_at": datetime.now(UTC)})
    monkeypatch.setattr(calib_model, "quarantine_for_dataset",
                        lambda conn, ds: dict(state["quarantine"]))
    return run_id, state


def test_unaffected_publication_lists_all_rows(context):
    run_id, state = context
    release = exports.publication(run_id)
    assert release["handoff_status"]["status"] == "released"
    assert len(release["artifact"]["records"]) == 11


def test_training_impact_blocks_release_and_worklist(context):
    run_id, state = context
    state["quarantine"] = {"r0": 1}
    release = exports.publication(run_id)
    assert release["handoff_status"]["status"] == "stopped"
    with pytest.raises(Problem) as stopped:
        exports.artifact_slice(run_id, "all", 100, 0)
    assert stopped.value.code == "handoff_stopped"


def test_hold_for_review_quarantine_filters_worklist_and_keeps_totals_consistent(context):
    run_id, state = context
    # r0..r8 are the nine review items; quarantine one -> eight remain (gate met).
    state["quarantine"] = {"r0": 0}
    release = exports.publication(run_id)
    assert release["handoff_status"]["status"] == "released_with_quarantine"

    _, _, rows, page = exports.artifact_slice(run_id, "all", 100, 0)
    assert "r0" not in {r["id"] for r in rows}
    assert len(rows) == 10

    view = exports.workflow_view(run_id, "all", 100, 0, None)
    assert view["inspect_total"] == 8
    assert view["routine_total"] == 2
    assert view["total"] == 10
    assert len(view["items"]) == 10

    review_only = exports.artifact_slice(run_id, "review", 100, 0)[2]
    assert {r["id"] for r in review_only} == {f"r{i}" for i in range(1, 9)}


def test_csv_excludes_quarantined_rows(context):
    run_id, state = context
    state["quarantine"] = {"r0": 0}
    release = exports.publication(run_id)
    csv_text = exports.render_csv(release)
    body = csv_text.splitlines()
    assert body[0].startswith("id,")
    ids = {line.split(",")[0] for line in body[1:]}
    assert "r0" not in ids
    assert len(ids) == 10


def test_quarantine_dropping_below_eight_stops_the_handoff(context):
    run_id, state = context
    state["quarantine"] = {"r0": 0, "r1": 0}  # nine review items -> seven remain
    release = exports.publication(run_id)
    assert release["handoff_status"]["status"] == "stopped"
    assert release["handoff_status"]["reason"] == "insufficient_hold_for_review"
