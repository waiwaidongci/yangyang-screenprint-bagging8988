"""Concurrency and idempotency of release-claim registration.

PostgreSQL is unavailable in this environment, so an in-memory SQLite database
with a small psycopg-shaped shim exercises the same unique-constraint semantics
(one row per (run, item), one row per (run, request key)) that the production
migration enforces.
"""
import json
import sqlite3
import uuid

import pytest

from src.models import calibration as model


DDL = """
CREATE TABLE release_claims (
    id text PRIMARY KEY,
    run_id text NOT NULL,
    item_id text NOT NULL,
    claimant text NOT NULL,
    request_key text,
    snapshot text NOT NULL,
    claimed_at text NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (run_id, request_key),
    UNIQUE (run_id, item_id)
);
"""


class Json:
    def __init__(self, obj):
        self.obj = obj


def _adapt(value):
    if hasattr(value, "obj"):  # psycopg Jsonb wrapper (mapped to local Json)
        value = value.obj
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return value


class Cursor:
    def __init__(self, conn):
        self._conn = conn
        self._rows = None

    def execute(self, sql, params=()):
        adapted = tuple(_adapt(p) for p in params)
        # The production models use psycopg's %s placeholders; SQLite uses ?.
        sqlite_sql = sql.replace("%s", "?")
        cur = self._conn.execute(sqlite_sql, adapted)
        self._rows = cur.fetchall()
        cur.close()
        return self

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, None
        return rows or []


class Conn:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        return Cursor(self.raw).execute(sql, params)


@pytest.fixture()
def conn(monkeypatch):
    # The production code catches psycopg.UniqueViolation; SQLite raises
    # IntegrityError for the same unique-index conflicts.
    monkeypatch.setattr(model, "UniqueViolation", sqlite3.IntegrityError)
    monkeypatch.setattr(model, "Jsonb", Json)
    monkeypatch.setattr(model, "uuid4", lambda: str(uuid.uuid4()))
    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    raw.execute(DDL)
    raw.commit()
    yield Conn(raw)
    raw.close()


RUN = "run-1"
SNAPSHOT = {"id": "item-1", "predicted_strip_ml": 12.0, "review": True}


def test_first_claim_is_created(conn):
    row, outcome = model.insert_claim(conn, RUN, "item-1", "alice", "key-1", SNAPSHOT)
    assert outcome == "created"
    assert row["item_id"] == "item-1"
    assert json.loads(row["snapshot"])["id"] == "item-1"


def test_retry_with_same_key_returns_original_without_new_row(conn):
    first, outcome1 = model.insert_claim(conn, RUN, "item-1", "alice", "key-1", SNAPSHOT)
    assert outcome1 == "created"
    # Same idempotency key, even with a different claimed item, is a replay.
    second, outcome2 = model.insert_claim(conn, RUN, "item-2", "alice", "key-1", SNAPSHOT)
    assert outcome2 == "idempotent_replay"
    assert second["id"] == first["id"]
    rows = model.claims_for_run(conn, RUN)
    assert len(rows) == 1


def test_second_claimant_for_same_item_loses_first_committer_wins(conn):
    model.insert_claim(conn, RUN, "item-1", "alice", "key-a", SNAPSHOT)
    taken, outcome = model.insert_claim(conn, RUN, "item-1", "bob", "key-b", SNAPSHOT)
    assert outcome == "already_claimed"
    assert taken["claimant"] == "alice"
    rows = model.claims_for_run(conn, RUN)
    assert len(rows) == 1


def test_distinct_items_and_keys_both_register(conn):
    model.insert_claim(conn, RUN, "item-1", "alice", "key-1", SNAPSHOT)
    row, outcome = model.insert_claim(conn, RUN, "item-2", "bob", "key-2", SNAPSHOT)
    assert outcome == "created"
    assert {r["item_id"] for r in model.claims_for_run(conn, RUN)} == {"item-1", "item-2"}


def test_null_request_keys_still_enforce_single_owner_per_item(conn):
    model.insert_claim(conn, RUN, "item-1", "alice", None, SNAPSHOT)
    taken, outcome = model.insert_claim(conn, RUN, "item-1", "bob", None, SNAPSHOT)
    assert outcome == "already_claimed"
    assert taken["claimant"] == "alice"


def test_claims_are_scoped_per_run(conn):
    model.insert_claim(conn, "run-1", "item-1", "alice", "key-1", SNAPSHOT)
    row, outcome = model.insert_claim(conn, "run-2", "item-1", "bob", "key-1", SNAPSHOT)
    assert outcome == "created"
    assert row["run_id"] == "run-2"
    assert len(model.claims_for_run(conn, "run-1")) == 1
    assert len(model.claims_for_run(conn, "run-2")) == 1
