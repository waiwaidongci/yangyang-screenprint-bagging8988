from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CalibrationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    cup_id: str = Field(min_length=1, max_length=48)
    error_window_start: datetime
    error_window_end: datetime
    finding: str = Field(min_length=8, max_length=600)

    @model_validator(mode="after")
    def _ordered_window(self):
        if self.error_window_start >= self.error_window_end:
            raise ValueError("error_window_start must precede error_window_end.")
        return self


class ImpactSummary(BaseModel):
    dataset_id: UUID
    impact: Literal["none", "hold_for_review", "training"]
    traced_count: int
    training_count: int
    hold_for_review_count: int
    observation_ids: list[str]
    training_ids: list[str]
    hold_for_review_ids: list[str]


class CalibrationItem(BaseModel):
    id: UUID
    cup_id: str
    error_window_start: datetime
    error_window_end: datetime
    finding: str
    recorded_by: UUID | None
    created_at: datetime
    impacts: list[ImpactSummary] = []


class CorrectedDatasetInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source_dataset_id: UUID
    name: str = Field(min_length=3, max_length=120, pattern=r"^[^/\\]+$")


class HandoffClaimInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    item_id: str = Field(min_length=1, max_length=48)
    claimant: str = Field(min_length=1, max_length=96)


class HandoffClaimItem(BaseModel):
    id: UUID
    run_id: UUID
    item_id: str
    claimant: str
    request_key: str | None
    snapshot: dict
    claimed_at: datetime
    outcome: Literal["created", "idempotent_replay", "already_claimed"] | None = None
