from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.calibration import HandoffClaimInput, HandoffClaimItem
from src.services import calibration, handoff_claims


router = APIRouter(prefix="/runs/{run_id}", tags=["Handoff claims"])


@router.get("/handoff-status")
def handoff_status(run_id: UUID, _user=Depends(current_user)):
    """Whether the handoff is releasable, stopped, or released minus misreads."""
    return calibration.run_handoff_status(run_id)


@router.post("/claims", response_model=HandoffClaimItem)
def claim(
    run_id: UUID,
    data: HandoffClaimInput,
    response: Response,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"claim:{user['id']}", 30):
        raise Problem(429, "claim_limited", "Claim quota reached.")
    claim_row, outcome = handoff_claims.claim(run_id, data, user["id"], key)
    if outcome == "already_claimed":
        # First committed registration wins; report the conflict, not a new row.
        raise Problem(409, "handoff_item_claimed",
                      "That handoff item was already claimed by another requester.")
    # A retried idempotency key returns the original registration (200), a first
    # claim returns 201. response_model handles UUID/datetime encoding safely.
    response.status_code = 200 if outcome == "idempotent_replay" else 201
    return {**claim_row, "outcome": outcome}


@router.get("/claims", response_model=list[HandoffClaimItem])
def list_claims(run_id: UUID, _user=Depends(current_user)):
    return handoff_claims.list_claims(run_id)


@router.get("/claims/{claim_id}", response_model=HandoffClaimItem)
def read_claim(run_id: UUID, claim_id: UUID, _user=Depends(current_user)):
    # Already-collected handoffs are read back exactly as originally issued.
    claim_row = handoff_claims.read_claim(claim_id)
    if claim_row["run_id"] != run_id:
        raise Problem(404, "claim_missing", "Handoff claim was not found.")
    return claim_row
