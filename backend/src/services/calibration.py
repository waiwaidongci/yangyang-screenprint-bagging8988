from src.database import pool
from src.domain import calibration as domain
from src.errors import Problem
from src.models import audit, calibration as model, datasets, runs
from src.services.datasets import prepare
from src.schemas.datasets import DatasetInput


def _impact_summaries(conn, calibration_id):
    rows = model.impacts_for_calibration(conn, calibration_id)
    grouped = {}
    for row in rows:
        bucket = grouped.setdefault(
            row["dataset_id"],
            {"dataset_id": row["dataset_id"], "observation_ids": [], "training_ids": [],
             "hold_for_review_ids": [], "training_count": 0, "hold_for_review_count": 0},
        )
        bucket["observation_ids"].append(row["observation_id"])
        if row["observed"] == 1:
            bucket["training_ids"].append(row["observation_id"])
            bucket["training_count"] += 1
        else:
            bucket["hold_for_review_ids"].append(row["observation_id"])
            bucket["hold_for_review_count"] += 1
    summaries = []
    for bucket in grouped.values():
        bucket["traced_count"] = len(bucket["observation_ids"])
        if bucket["training_count"]:
            bucket["impact"] = "training"
        elif bucket["hold_for_review_count"]:
            bucket["impact"] = "hold_for_review"
        else:
            bucket["impact"] = "none"
        summaries.append(bucket)
    return summaries


def record_calibration(data, actor_id):
    """Register a late finding and quarantine every observation it traces."""
    with pool.connection() as conn:
        # Serialise concurrent findings so the first committed record wins.
        model.lock_cup(conn, data.cup_id)
        existing = model.get_calibration(
            conn, data.cup_id, data.error_window_start, data.error_window_end,
        )
        if existing is not None:
            raise Problem(409, "calibration_conflict",
                          "An identical cup and usage window was already recorded.")
        record = model.insert_calibration(conn, data, actor_id)
        for batch in datasets.all_datasets(conn):
            summary = domain.assess_impact(
                batch["rows"], data.cup_id, data.error_window_start, data.error_window_end,
            )
            if summary["impact"] == "none":
                continue
            for row_id in summary["training_ids"]:
                model.add_quarantine(conn, record["id"], batch["id"], row_id, 1)
            for row_id in summary["hold_for_review_ids"]:
                model.add_quarantine(conn, record["id"], batch["id"], row_id, 0)
        audit.record(conn, actor_id, "calibration.recorded", record["id"],
                     {"cup_id": data.cup_id, "finding": data.finding})
        summaries = _impact_summaries(conn, record["id"])
    return {**record, "impacts": summaries}


def list_calibrations(limit, offset):
    with pool.connection() as conn:
        records = model.latest_calibrations(conn, limit, offset)
        result = []
        for record in records:
            result.append({**record, "impacts": _impact_summaries(conn, record["id"])})
    return result


def read_calibration(calibration_id):
    with pool.connection() as conn:
        record = model.retrieve_calibration(conn, calibration_id)
        if record is None:
            raise Problem(404, "calibration_missing", "Calibration record was not found.")
        summaries = _impact_summaries(conn, calibration_id)
    return {**record, "impacts": summaries}


def corrected_dataset(data, actor_id):
    """Build a clean batch with all quarantined misread rows removed."""
    with pool.connection() as conn:
        source = datasets.retrieve(conn, data.source_dataset_id)
        if source is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        quarantined = model.quarantine_for_dataset(conn, source["id"])
        if not quarantined:
            raise Problem(422, "no_quarantined_rows",
                          "This batch has no misread readings to remove.")
        clean_rows = domain.exclude_rows(source["rows"], set(quarantined))
    payload = DatasetInput(name=data.name, rows=clean_rows)
    rows, checksum = prepare(payload)
    with pool.connection() as conn:
        item, created = datasets.insert(conn, data.name, checksum, rows, actor_id)
        if item["checksum"] != checksum:
            raise Problem(409, "dataset_name_conflict",
                          "That name already identifies different observations.")
        if created:
            audit.record(conn, actor_id, "dataset.corrected", item["id"],
                         {"source_dataset_id": str(data.source_dataset_id),
                          "removed": len(quarantined), "checksum": checksum})
    return item


def dataset_impact(dataset_id):
    """Combined impact of every finding that quarantined rows in this batch."""
    with pool.connection() as conn:
        batch = datasets.retrieve(conn, dataset_id)
        if batch is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        quarantined = model.quarantine_for_dataset(conn, dataset_id)
    training_ids = [oid for oid, kind in quarantined.items() if kind == 1]
    hold_ids = [oid for oid, kind in quarantined.items() if kind == 0]
    if training_ids:
        impact = "training"
    elif hold_ids:
        impact = "hold_for_review"
    else:
        impact = "none"
    return {
        "dataset_id": dataset_id, "impact": impact,
        "quarantined_count": len(quarantined),
        "training_count": len(training_ids), "hold_for_review_count": len(hold_ids),
        "quarantined_ids": sorted(quarantined),
    }


def run_handoff_status(run_id):
    """Evaluate a run against all calibration findings touching its dataset."""
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        if run["report"] is None:
            raise Problem(409, "run_not_complete", "The run has no published report.")
        quarantined = model.quarantine_for_dataset(conn, run["dataset_id"])
    kinds = set(quarantined.values())
    impact = "training" if 1 in kinds else ("hold_for_review" if 0 in kinds else "none")
    status = domain.handoff_status(run["report"], impact, set(quarantined))
    return {"run_id": run_id, "dataset_id": run["dataset_id"], **status,
            "quarantined_ids": sorted(quarantined)}
