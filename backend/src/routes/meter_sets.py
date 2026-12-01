from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.security import current_user, require
from src.schemas.meter_sets import (
    MeterSetDetail,
    MeterSetInput,
    MeterSetSummary,
    TimeSyncItem,
    TimeSyncReplacement,
)
from src.services import meter_sets


router = APIRouter(prefix="/meter-sets", tags=["Multi-meter alignment"])


@router.post("", response_model=MeterSetDetail, status_code=201)
def create_set(data: MeterSetInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"meter-set:{user['id']}", 12):
        raise Problem(429, "meter_set_limited", "Meter-set quota reached.")
    return meter_sets.create_set(data, user["id"])


@router.get("", response_model=list[MeterSetSummary])
def list_sets(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return meter_sets.list_sets(limit, offset)


@router.get("/{meter_set_id}", response_model=MeterSetDetail)
def detail(meter_set_id: UUID, _user=Depends(current_user)):
    return meter_sets.detail(meter_set_id)


@router.get("/{meter_set_id}/time-syncs", response_model=list[TimeSyncItem])
def sync_history(meter_set_id: UUID, _user=Depends(current_user)):
    return meter_sets.sync_history(meter_set_id)


@router.post("/{meter_set_id}/time-syncs/replacement", response_model=MeterSetDetail)
def replace_sync(
    meter_set_id: UUID,
    data: TimeSyncReplacement,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"sync-replace:{user['id']}", 20):
        raise Problem(429, "sync_limited", "Time-sync correction quota reached.")
    return meter_sets.replace_sync(meter_set_id, data, user["id"])
