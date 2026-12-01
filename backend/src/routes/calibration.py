from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.calibration import (
    CalibrationInput,
    CalibrationItem,
    CorrectedDatasetInput,
)
from src.schemas.datasets import DatasetItem
from src.services import calibration


router = APIRouter(prefix="/calibrations", tags=["Measuring-cup calibration"])


@router.post("", response_model=CalibrationItem, status_code=201)
def record(data: CalibrationInput, user=Depends(require(Role.REVIEWER))):
    if not write_allowed(f"calibration:{user['id']}", 20):
        raise Problem(429, "calibration_limited", "Calibration quota reached.")
    return calibration.record_calibration(data, user["id"])


@router.get("", response_model=list[CalibrationItem])
def list_calibrations(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return calibration.list_calibrations(limit, offset)


@router.get("/{calibration_id}", response_model=CalibrationItem)
def read(calibration_id: UUID, _user=Depends(current_user)):
    return calibration.read_calibration(calibration_id)


@router.post("/corrected-dataset", response_model=DatasetItem, status_code=201)
def corrected_dataset(data: CorrectedDatasetInput, user=Depends(require(Role.ANALYST))):
    """Recompute path: drop quarantined misreads and mint a clean batch."""
    if not write_allowed(f"correct:{user['id']}", 20):
        raise Problem(429, "calibration_limited", "Correction quota reached.")
    return calibration.corrected_dataset(data, user["id"])
