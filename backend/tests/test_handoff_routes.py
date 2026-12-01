"""HTTP layer for handoff claims using FastAPI's TestClient with doubles."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.app import app
from src.services import handoff_claims


RUN_ID = uuid4()
CLAIM_ID = uuid4()
ANALYST = {"id": uuid4(), "username": "analyst", "role": "analyst"}


def claim_row(outcome_key):
    return {"id": CLAIM_ID, "run_id": RUN_ID, "item_id": "item-1", "claimant": "alice",
            "request_key": "key-1", "snapshot": {"id": "item-1", "predicted_strip_ml": 12.0},
            "claimed_at": datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)}


@pytest.fixture()
def client(monkeypatch):
    from src.principal import current_user
    from src.routes import handoff_claims as claims_route

    async def fake_user():
        return ANALYST

    app.dependency_overrides[current_user] = fake_user
    # The route binds write_allowed by name at import; patch that binding.
    monkeypatch.setattr(claims_route, "write_allowed", lambda *a, **k: True)
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_first_claim_returns_201_and_encodes_uuid_and_datetime(client, monkeypatch):
    monkeypatch.setattr(handoff_claims, "claim",
                        lambda run_id, data, actor, key: (claim_row("created"), "created"))
    resp = client.post(
        f"/api/runs/{RUN_ID}/claims",
        json={"item_id": "item-1", "claimant": "alice"},
        headers={"Idempotency-Key": "key-1"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["id"] == str(CLAIM_ID)
    assert body["run_id"] == str(RUN_ID)
    assert body["claimed_at"].startswith("2026-11-01T10:00:00")
    assert body["outcome"] == "created"
    assert body["snapshot"]["predicted_strip_ml"] == 12.0


def test_idempotent_replay_returns_200_same_identifier(client, monkeypatch):
    monkeypatch.setattr(handoff_claims, "claim",
                        lambda run_id, data, actor, key: (claim_row("replay"), "idempotent_replay"))
    resp = client.post(
        f"/api/runs/{RUN_ID}/claims",
        json={"item_id": "item-1", "claimant": "alice"},
        headers={"Idempotency-Key": "key-1"},
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == str(CLAIM_ID)
    assert resp.json()["outcome"] == "idempotent_replay"


def test_already_claimed_returns_409(client, monkeypatch):
    monkeypatch.setattr(handoff_claims, "claim",
                        lambda run_id, data, actor, key: (claim_row("taken"), "already_claimed"))
    resp = client.post(
        f"/api/runs/{RUN_ID}/claims",
        json={"item_id": "item-1", "claimant": "bob"},
        headers={"Idempotency-Key": "key-2"},
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "handoff_item_claimed"


def test_unauthenticated_request_is_rejected(client):
    # No dependency override applies to a request without a bearer token.
    app.dependency_overrides.clear()
    resp = client.post(
        f"/api/runs/{RUN_ID}/claims", json={"item_id": "item-1", "claimant": "alice"},
    )
    assert resp.status_code == 401


def test_invalid_body_returns_422(client):
    resp = client.post(f"/api/runs/{RUN_ID}/claims", json={"item_id": "item-1"})
    assert resp.status_code == 422
