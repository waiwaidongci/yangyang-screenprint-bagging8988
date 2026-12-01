"""Service orchestration with in-memory doubles and the real domain rules."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from src.errors import Problem
from src.models import audit as audit_model
from src.models import calibration as calib_model
from src.models import datasets as datasets_model
from src.models import reviews as reviews_model
from src.models import runs as runs_model
from src.schemas.calibration import CalibrationInput, HandoffClaimInput
from src.services import calibration as svc_cal
from src.services import handoff_claims as svc_claims


UTC = timezone.utc
START = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
END = datetime(2026, 11, 1, 16, 0, tzinfo=UTC)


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


class Store:
    def __init__(self):
        self.datasets = {}
        self.quarantine_rows = []
        self.quarantine = {}
        self.runs = {}
        self.reviews = {}
        self.claims = []
        self.calibrations = {}
        self.audit = []


@pytest.fixture()
def store(monkeypatch):
    state = Store()
    pool = FakePool()
    monkeypatch.setattr(svc_cal, "pool", pool)
    monkeypatch.setattr(svc_claims, "pool", pool)

    monkeypatch.setattr(calib_model, "lock_cup", lambda conn, cup: None)
    monkeypatch.setattr(
        calib_model, "get_calibration",
        lambda conn, cup, start, end: state.calibrations.get((cup, start, end)),
    )

    def insert_calibration(conn, data, actor):
        record = {"id": uuid4(), "cup_id": data.cup_id,
                  "error_window_start": data.error_window_start,
                  "error_window_end": data.error_window_end, "finding": data.finding,
                  "recorded_by": actor, "created_at": datetime.now(UTC)}
        state.calibrations[(data.cup_id, data.error_window_start, data.error_window_end)] = record
        return record

    monkeypatch.setattr(calib_model, "insert_calibration", insert_calibration)

    def add_quarantine(conn, cal_id, ds_id, obs_id, observed):
        state.quarantine_rows.append((cal_id, ds_id, obs_id, observed))
        state.quarantine.setdefault(ds_id, {})[obs_id] = observed
        return {"id": len(state.quarantine_rows)}

    monkeypatch.setattr(calib_model, "add_quarantine", add_quarantine)
    monkeypatch.setattr(
        calib_model, "quarantine_for_dataset",
        lambda conn, ds_id: dict(state.quarantine.get(ds_id, {})),
    )
    monkeypatch.setattr(
        calib_model, "impacts_for_calibration",
        lambda conn, cal_id: [
            {"dataset_id": ds, "observation_id": oid, "observed": kind}
            for (cid, ds, oid, kind) in state.quarantine_rows if cid == cal_id
        ],
    )

    def insert_claim(conn, run_id, item_id, claimant, request_key, snapshot):
        if request_key is not None:
            replay = next((c for c in state.claims
                           if c["run_id"] == run_id and c["request_key"] == request_key), None)
            if replay:
                return replay, "idempotent_replay"
        taken = next((c for c in state.claims if c["run_id"] == run_id and c["item_id"] == item_id), None)
        if taken:
            return taken, "already_claimed"
        row = {"id": uuid4(), "run_id": run_id, "item_id": item_id, "claimant": claimant,
               "request_key": request_key, "snapshot": snapshot,
               "claimed_at": datetime.now(UTC)}
        state.claims.append(row)
        return row, "created"

    monkeypatch.setattr(calib_model, "insert_claim", insert_claim)
    monkeypatch.setattr(calib_model, "get_claim",
                        lambda conn, claim_id: next((c for c in state.claims if c["id"] == claim_id), None))
    monkeypatch.setattr(calib_model, "claims_for_run",
                        lambda conn, run_id: [c for c in state.claims if c["run_id"] == run_id])

    monkeypatch.setattr(datasets_model, "retrieve", lambda conn, ds_id: state.datasets.get(ds_id))
    monkeypatch.setattr(datasets_model, "all_datasets", lambda conn: list(state.datasets.values()))

    def insert_dataset(conn, name, checksum, rows, actor):
        item = {"id": uuid4(), "name": name, "checksum": checksum,
                "row_count": len(rows), "created_at": datetime.now(UTC)}
        state.datasets[item["id"]] = {**item, "rows": rows}
        return item, True

    monkeypatch.setattr(datasets_model, "insert", insert_dataset)
    monkeypatch.setattr(runs_model, "retrieve",
                        lambda conn, run_id, lock=False: state.runs.get(run_id))
    monkeypatch.setattr(reviews_model, "retrieve",
                        lambda conn, run_id: state.reviews.get(run_id))
    monkeypatch.setattr(audit_model, "record",
                        lambda conn, actor, action, resource, details: state.audit.append(action))
    return state


def valid_row(oid, observed=1, cup="cup-A", at=None):
    return {"id": oid, "mesh_area_cm2": 500.0, "residue_pct": 10.0, "dry_minutes": 12.0,
            "strip_ml": 120.0 if observed else 0.0, "observed": observed,
            "cup_id": cup, "observed_at": at or datetime(2026, 11, 1, 10, 0, tzinfo=UTC)}


def record(oid, review):
    return {"id": oid, "predicted_strip_ml": 12.0, "p90_strip_ml": 14.0,
            "bath_action": "combine_standard_batch", "prepared_strip_ml": 15, "review": review}


def make_run(store, dataset_id, records):
    run_id = uuid4()
    store.datasets.setdefault(dataset_id, {"id": dataset_id, "name": "batch",
                                           "checksum": "0" * 64, "rows": []})
    store.runs[run_id] = {
        "id": run_id, "dataset_id": dataset_id, "state": "succeeded",
        "report": {"dataset_sha256": "0" * 64,
                   "artifact": {"columns": list(records[0]), "records": records}},
    }
    store.reviews[run_id] = {"run_id": run_id, "verdict": "approve",
                             "note": "meets threshold", "reviewer": "reviewer",
                             "created_at": datetime.now(UTC)}
    return run_id


def test_unaffected_handoff_claim_lifecycle_and_idempotent_retry(store):
    ds = uuid4()
    run_id = make_run(store, ds, [record("a", True), record("b", False)])
    payload = HandoffClaimInput(item_id="a", claimant="alice")

    first, outcome = svc_claims.claim(run_id, payload, uuid4(), "key-1")
    assert outcome == "created"
    # Retrying the same idempotency key never registers a second claim.
    replay, replay_outcome = svc_claims.claim(run_id, payload, uuid4(), "key-1")
    assert replay_outcome == "idempotent_replay"
    assert replay["id"] == first["id"]
    assert len(store.claims) == 1
    # Another claimant cannot take an item already handed out.
    conflict, conflict_outcome = svc_claims.claim(
        run_id, HandoffClaimInput(item_id="a", claimant="bob"), uuid4(), "key-2")
    assert conflict_outcome == "already_claimed"
    assert conflict["claimant"] == "alice"
    assert len(store.claims) == 1


def test_hold_for_review_quarantine_removes_misread_item_but_keeps_forecast(store):
    ds = uuid4()
    records = [record(f"r{i}", True) for i in range(10)] + [record("routine-1", False)]
    run_id = make_run(store, ds, records)
    # One hold-for-review misread leaves nine review items (>= 8): forecast kept.
    store.quarantine[ds] = {"r0": 0}

    with pytest.raises(Problem) as blocked:
        svc_claims.claim(run_id, HandoffClaimInput(item_id="r0", claimant="alice"), uuid4(), "k")
    assert blocked.value.code == "handoff_item_unavailable"

    surviving, outcome = svc_claims.claim(
        run_id, HandoffClaimInput(item_id="r1", claimant="alice"), uuid4(), "k2")
    assert outcome == "created"
    # The surviving item is handed out with its original predicted value.
    assert surviving["snapshot"]["predicted_strip_ml"] == 12.0
    assert surviving["snapshot"]["handoff_status"] == "released_with_quarantine"


def test_hold_for_review_below_eight_stops_the_handoff(store):
    ds = uuid4()
    records = [record(f"r{i}", True) for i in range(8)]
    run_id = make_run(store, ds, records)
    # Removing two leaves six review items, below the required eight.
    store.quarantine[ds] = {"r0": 0, "r1": 0}
    with pytest.raises(Problem) as stopped:
        svc_claims.claim(run_id, HandoffClaimInput(item_id="r2", claimant="alice"), uuid4(), "k")
    assert stopped.value.code == "handoff_stopped"
    assert store.claims == []


def test_training_impact_stops_handoff_even_if_review_count_is_high(store):
    ds = uuid4()
    records = [record(f"r{i}", True) for i in range(12)]
    run_id = make_run(store, ds, records)
    # A completed (observed=1) misread entered training/buffer: always stop.
    store.quarantine[ds] = {"r0": 1}
    with pytest.raises(Problem) as stopped:
        svc_claims.claim(run_id, HandoffClaimInput(item_id="r1", claimant="alice"), uuid4(), "k")
    assert stopped.value.code == "handoff_stopped"
    assert store.claims == []


def test_record_calibration_traces_training_and_hold_rows(store):
    ds = uuid4()
    rows = [
        valid_row("t1", observed=1), valid_row("t2", observed=1),
        valid_row("h1", observed=0), valid_row("h2", observed=0),
        valid_row("other-cup", observed=1, cup="cup-B"),
        valid_row("other-time", observed=1, at=datetime(2026, 11, 2, tzinfo=UTC)),
    ]
    store.datasets[ds] = {"id": ds, "name": "batch", "checksum": "x", "rows": rows}
    payload = CalibrationInput(cup_id="cup-A", error_window_start=START,
                               error_window_end=END, finding="cup scale misread for shift")
    result = svc_cal.record_calibration(payload, uuid4())

    impacts = {item["dataset_id"]: item for item in result["impacts"]}
    summary = impacts[ds]
    assert summary["impact"] == "training"
    assert sorted(summary["training_ids"]) == ["t1", "t2"]
    assert sorted(summary["hold_for_review_ids"]) == ["h1", "h2"]
    # Quarantine rows carry the observed kind that drives the downstream gate.
    kinds = {oid: kind for (_cid, _ds, oid, kind) in store.quarantine_rows}
    assert kinds["t1"] == 1 and kinds["h1"] == 0
    assert "other-cup" not in kinds and "other-time" not in kinds
    assert "calibration.recorded" in store.audit


def test_duplicate_calibration_for_same_cup_and_window_is_rejected(store):
    store.calibrations[("cup-A", START, END)] = {"id": uuid4()}
    payload = CalibrationInput(cup_id="cup-A", error_window_start=START,
                               error_window_end=END, finding="duplicate finding entry here")
    with pytest.raises(Problem) as conflict:
        svc_cal.record_calibration(payload, uuid4())
    assert conflict.value.code == "calibration_conflict"


def test_corrected_dataset_drops_quarantined_rows_then_recomputes(store):
    ds = uuid4()
    rows = [valid_row(f"s{i:02d}", observed=(i % 2)) for i in range(40)]
    store.datasets[ds] = {"id": ds, "name": "source", "checksum": "old", "rows": rows}
    store.quarantine[ds] = {"s01": 0, "s02": 1}

    item = svc_cal.corrected_dataset(
        type("Input", (), {"source_dataset_id": ds, "name": "corrected-batch"})(), uuid4())
    clean = store.datasets[item["id"]]["rows"]
    assert len(clean) == 38
    assert all(row["id"] not in {"s01", "s02"} for row in clean)
    assert "dataset.corrected" in store.audit


def test_run_handoff_status_reflects_training_stop(store):
    ds = uuid4()
    run_id = make_run(store, ds, [record(f"r{i}", True) for i in range(12)])
    store.quarantine[ds] = {"r0": 1}
    status = svc_cal.run_handoff_status(run_id)
    assert status["status"] == "stopped"
    assert status["reason"] == "misread_entered_training"


def test_read_claim_returns_original_snapshot_after_collection(store):
    ds = uuid4()
    run_id = make_run(store, ds, [record("a", True)])
    created, _ = svc_claims.claim(
        run_id, HandoffClaimInput(item_id="a", claimant="alice"), uuid4(), "key-1")
    fetched = svc_claims.read_claim(created["id"])
    assert fetched["id"] == created["id"]
    assert fetched["snapshot"]["id"] == "a"
