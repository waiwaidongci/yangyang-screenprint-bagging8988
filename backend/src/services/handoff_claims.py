from src.database import pool
from src.domain import calibration as domain
from src.enums import Verdict
from src.errors import Problem
from src.models import audit, calibration as model, reviews, runs


def _eligible_records(run, quarantined):
    """Surviving artifact rows when the run is still releasable."""
    status = domain.handoff_status(run["report"], _impact(quarantined), set(quarantined))
    if status["status"] == "stopped":
        raise Problem(409, "handoff_stopped", status["detail"])
    records = run["report"]["artifact"]["records"]
    if quarantined:
        records = domain.filtered_records(run["report"], set(quarantined))
    return records, status


def _impact(quarantined):
    kinds = set(quarantined.values())
    if 1 in kinds:
        return "training"
    if 0 in kinds:
        return "hold_for_review"
    return "none"


def _approved_run(conn, run_id, lock=False):
    run = runs.retrieve(conn, run_id, lock=lock)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Publication requires reviewer approval.")
    return run, review


def claim(run_id, data, actor_id, request_key):
    with pool.connection() as conn:
        run, _review = _approved_run(conn, run_id, lock=True)
        quarantined = model.quarantine_for_dataset(conn, run["dataset_id"])
        records, status = _eligible_records(run, quarantined)
        target = next((row for row in records if row["id"] == data.item_id), None)
        if target is None:
            # A stopped/quarantined item is no longer claimable, even by its old id.
            raise Problem(404, "handoff_item_unavailable",
                          "That handoff item is not available for this release.")
        snapshot = {**target, "handoff_status": status["status"]}
        claim_row, outcome = model.insert_claim(
            conn, run_id, data.item_id, data.claimant, request_key, snapshot,
        )
        audit.record(conn, actor_id, "handoff.claimed", run_id,
                     {"item_id": data.item_id, "outcome": outcome})
    return claim_row, outcome


def read_claim(claim_id):
    with pool.connection() as conn:
        claim_row = model.get_claim(conn, claim_id)
        if claim_row is None:
            raise Problem(404, "claim_missing", "Handoff claim was not found.")
        # Already-collected handoffs stay readable exactly as originally issued.
        return claim_row


def list_claims(run_id):
    with pool.connection() as conn:
        if runs.retrieve(conn, run_id) is None:
            raise Problem(404, "run_missing", "Run was not found.")
        return model.claims_for_run(conn, run_id)
