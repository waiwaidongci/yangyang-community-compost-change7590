from uuid import UUID

from fastapi import APIRouter, Depends

from src.enums import Role
from src.security import current_user, require
from src.schemas.meter_sets import NoticeItem
from src.services import meter_sets


router = APIRouter(prefix="/meter-sets/{meter_set_id}/notices", tags=["Change notices"])


@router.get("", response_model=list[NoticeItem])
def list_notices(meter_set_id: UUID, _user=Depends(current_user)):
    return meter_sets.notices(meter_set_id)


@router.post("/{notice_id}/sign", response_model=NoticeItem)
def sign_notice(meter_set_id: UUID, notice_id: UUID, user=Depends(require(Role.ANALYST))):
    # The outgoing duty officer signs off the handoff notice.
    return meter_sets.sign_notice(meter_set_id, notice_id, user["id"])


@router.post("/{notice_id}/withdrawal", response_model=NoticeItem)
def request_withdrawal(meter_set_id: UUID, notice_id: UUID, user=Depends(require(Role.ANALYST))):
    return meter_sets.request_withdrawal(meter_set_id, notice_id, user["id"])


@router.post("/{notice_id}/withdrawal/confirm", response_model=NoticeItem)
def confirm_withdrawal(meter_set_id: UUID, notice_id: UUID, user=Depends(require(Role.REVIEWER))):
    # The successor (reviewer) confirms the withdrawal of a signed notice.
    return meter_sets.confirm_withdrawal(meter_set_id, notice_id, user["id"])


@router.post("/{notice_id}/withdrawal/reject", response_model=NoticeItem)
def reject_withdrawal(meter_set_id: UUID, notice_id: UUID, user=Depends(require(Role.REVIEWER))):
    return meter_sets.reject_withdrawal(meter_set_id, notice_id, user["id"])
