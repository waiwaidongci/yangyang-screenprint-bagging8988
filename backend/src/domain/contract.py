"""Input contract for 丝印版退版耗液量."""
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-screenprint-bagging'
TITLE = '丝印版退版耗液量'
METHOD = '袋装样条回归'
TEAM = '禾野丝网印刷共享工房的退版配液岗'
WORKFLOW = '每个回收网版的面积、残墨覆盖和烘干时间不同，直接按面积下料容易漏掉高残墨的非线性需求，退版台又需要同步估计耗液量的波动。'
DOWNSTREAM = '交接退版耗液量、保守备液量和需要单独分槽处理的网版编码。'
RESOURCE = 'screen-reclaim-samples'
SAMPLE_FILE = 'screen-reclaim-mesh-12.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'predicted_strip_ml'

# Minimum number of retained hold-for-review (留验) items for a releasable handoff.
MIN_REVIEW_ITEMS = 8


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    mesh_area_cm2: float = Field(ge=50, le=9000)
    residue_pct: float = Field(ge=0, le=100)
    dry_minutes: float = Field(ge=0, le=180)
    strip_ml: float = Field(ge=0, le=650)
    observed: int = Field(ge=0, le=1)
    # Measuring cup identifier and the usage instant the reading was taken.
    # Optional so historical batches without traceability stay valid.
    cup_id: str | None = Field(default=None, min_length=1, max_length=48)
    observed_at: datetime | None = None


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    members: int = Field(24, ge=12, le=50)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
