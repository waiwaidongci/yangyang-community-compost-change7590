from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.domain.contract import Observation, Parameters
from src.enums import MeterSetState, NoticeState, SyncStatus


class MeterLogInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    meter_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    allowed_offsets: list[int] = Field(min_length=1, max_length=64)
    rows: list[Observation] = Field(min_length=1, max_length=5000)


class TimeSyncInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    meter_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    local_slot: int | None = Field(default=None, ge=1, le=99999)
    reference_slot: int | None = Field(default=None, ge=1, le=99999)
    offset: int | None = Field(default=None, ge=-99998, le=99998)


class MeterSetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=3, max_length=120, pattern=r"^[^/\\]+$")
    meters: list[MeterLogInput] = Field(min_length=1, max_length=12)
    time_syncs: list[TimeSyncInput] = Field(default_factory=list, max_length=128)
    parameters: Parameters = Parameters()


class TimeSyncReplacement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    replacement: TimeSyncInput
    reason: str = Field(min_length=8, max_length=400)


class MeterSetSummary(BaseModel):
    id: UUID
    name: str
    state: MeterSetState
    parameters: Parameters
    input_checksum: str
    offsets: dict[str, int]
    consensus: list[dict[str, Any]]
    suspend_reason: str | None
    created_at: datetime
    recomputed_at: datetime


class MeterSetDetail(MeterSetSummary):
    provenance: dict[str, Any] | None
    boundaries: list[dict[str, Any]]
    stitched_preview: list[dict[str, Any]]
    suspend_detail: dict[str, Any] | None


class TimeSyncItem(BaseModel):
    id: UUID
    meter_id: str
    local_slot: int | None
    reference_slot: int | None
    offset: int | None
    status: SyncStatus
    created_at: datetime


class NoticeItem(BaseModel):
    id: UUID
    boundary_slot: int
    dominant_reading: str
    direction: int
    window_start_slot: int
    window_end_slot: int
    confirmation_strength: float
    confirming_sources: list[str]
    state: NoticeState
    created_at: datetime
    confirmed_at: datetime | None
