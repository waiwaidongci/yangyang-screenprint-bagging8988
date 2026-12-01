from uuid import uuid4

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb


def insert_calibration(conn, data, actor_id):
    return conn.execute(
        """INSERT INTO calibration_records
        (id, cup_id, error_window_start, error_window_end, finding, recorded_by)
        VALUES (%s,%s,%s,%s,%s,%s)
        ON CONFLICT (cup_id, error_window_start, error_window_end) DO NOTHING
        RETURNING *""",
        (uuid4(), data.cup_id, data.error_window_start, data.error_window_end,
         data.finding, actor_id),
    ).fetchone()


def lock_cup(conn, cup_id):
    """Serialise concurrent findings for the same cup within a transaction."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"cal:{cup_id}",))


def get_calibration(conn, cup_id, start, end):
    return conn.execute(
        """SELECT * FROM calibration_records
        WHERE cup_id=%s AND error_window_start=%s AND error_window_end=%s""",
        (cup_id, start, end),
    ).fetchone()


def latest_calibrations(conn, limit, offset):
    return conn.execute(
        "SELECT * FROM calibration_records ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def retrieve_calibration(conn, calibration_id):
    return conn.execute(
        "SELECT * FROM calibration_records WHERE id=%s", (calibration_id,),
    ).fetchone()


def add_quarantine(conn, calibration_id, dataset_id, observation_id, observed):
    return conn.execute(
        """INSERT INTO quarantined_observations
        (calibration_id, dataset_id, observation_id, observed)
        VALUES (%s,%s,%s,%s)
        ON CONFLICT (calibration_id, dataset_id, observation_id) DO NOTHING
        RETURNING id""",
        (calibration_id, dataset_id, observation_id, observed),
    ).fetchone()


def quarantine_for_dataset(conn, dataset_id):
    """Every observation id currently quarantined for a dataset, with its kind."""
    rows = conn.execute(
        """SELECT observation_id, observed FROM quarantined_observations
        WHERE dataset_id=%s""", (dataset_id,),
    ).fetchall()
    return {row["observation_id"]: row["observed"] for row in rows}


def impacts_for_calibration(conn, calibration_id):
    return conn.execute(
        """SELECT dataset_id, observation_id, observed FROM quarantined_observations
        WHERE calibration_id=%s ORDER BY id""", (calibration_id,),
    ).fetchall()


def insert_claim(conn, run_id, item_id, claimant, request_key, snapshot):
    """Register one handoff claim.

    The first committed registration wins.  A retried request carrying the same
    idempotency key returns the original claim instead of registering again; a
    request for an item another claimant already took reports the conflict.
    """
    if request_key is not None:
        replay = conn.execute(
            "SELECT * FROM release_claims WHERE run_id=%s AND request_key=%s",
            (run_id, request_key),
        ).fetchone()
        if replay is not None:
            return replay, "idempotent_replay"
    try:
        row = conn.execute(
            """INSERT INTO release_claims (id, run_id, item_id, claimant, request_key, snapshot)
            VALUES (%s,%s,%s,%s,%s,%s) RETURNING *""",
            (uuid4(), run_id, item_id, claimant, request_key, Jsonb(snapshot)),
        ).fetchone()
        return row, "created"
    except UniqueViolation:
        # Raced with another transaction; whichever committed first is the truth.
        if request_key is not None:
            replay = conn.execute(
                "SELECT * FROM release_claims WHERE run_id=%s AND request_key=%s",
                (run_id, request_key),
            ).fetchone()
            if replay is not None:
                return replay, "idempotent_replay"
        taken = conn.execute(
            "SELECT * FROM release_claims WHERE run_id=%s AND item_id=%s",
            (run_id, item_id),
        ).fetchone()
        return taken, "already_claimed"


def get_claim(conn, claim_id):
    return conn.execute("SELECT * FROM release_claims WHERE id=%s", (claim_id,)).fetchone()


def claims_for_run(conn, run_id):
    return conn.execute(
        "SELECT * FROM release_claims WHERE run_id=%s ORDER BY claimed_at DESC, id DESC",
        (run_id,),
    ).fetchall()
