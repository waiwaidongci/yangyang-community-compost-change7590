"""Orchestration for multi-meter alignment, recompute and notice transitions."""
import hashlib
import json

from src.database import pool
from src.domain import change_notice as cn
from src.domain import meters
from src.domain.contract import Parameters
from src.domain.meters import SuspendError
from src.enums import NoticeEvent, NoticeState
from src.errors import Problem
from src.models import audit, change_notices, meter_sets, time_sync
from src.schemas.meter_sets import MeterSetInput, TimeSyncReplacement


def _payload_meters(data: MeterSetInput):
    return [
        {"meter_id": meter.meter_id, "allowed_offsets": meter.allowed_offsets,
         "rows": [row.model_dump() for row in meter.rows]}
        for meter in data.meters
    ]


def _payload_syncs(syncs):
    return [
        {
            "meter_id": item.meter_id,
            "local_slot": item.local_slot,
            "reference_slot": item.reference_slot,
            "offset": item.offset,
        }
        for item in syncs
    ]


def _checksum(meters_payload, syncs_payload, parameters):
    body = {"meters": meters_payload, "time_syncs": syncs_payload, "parameters": parameters}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _active_syncs_payload(conn, meter_set_id):
    return [
        {
            "meter_id": row["meter_id"],
            "local_slot": row["local_slot"],
            "reference_slot": row["reference_slot"],
            "offset": row["offset"],
        }
        for row in time_sync.active_syncs(conn, meter_set_id)
    ]


def _run_domain(meters_payload, syncs_payload, parameters):
    """Pure recompute translated into either a stitched result or a suspension."""
    try:
        return meters.recompute(meters_payload, syncs_payload, parameters)
    except SuspendError as error:
        return {
            "status": "suspended",
            "reason": error.reason,
            "detail": error.detail,
            "consensus": [],
            "boundaries": [],
        }


STATE_EVENT = {
    NoticeState.HELD: NoticeEvent.HELD,
    NoticeState.ISSUED: NoticeEvent.ISSUED,
    NoticeState.WITHHELD: NoticeEvent.WITHHELD,
    NoticeState.REVOKED: NoticeEvent.REVOKED,
    NoticeState.WITHDRAWING: NoticeEvent.WITHDRAWAL_REQUESTED,
}


def _apply_notices(conn, meter_set_id, result, actor_id):
    existing = change_notices.list_for_set(conn, meter_set_id, lock=True)
    if result["status"] == "suspended":
        plan = cn.reconcile_on_suspend(existing)
    else:
        plan = cn.reconcile_on_recompute(existing, result["consensus"])

    for notice_id, new_state in plan["transitions"].items():
        change_notices.set_state(
            conn, notice_id, new_state, confirmed=new_state == NoticeState.SIGNED
        )
        change_notices.add_event(
            conn, notice_id, meter_set_id, STATE_EVENT[NoticeState(new_state)], actor_id
        )

    for spec in plan["create"]:
        state = NoticeState(spec.pop("state"))
        created = change_notices.insert(conn, meter_set_id, spec, state)
        change_notices.add_event(
            conn, created["id"], meter_set_id, STATE_EVENT[state], actor_id,
            {"state": state.value},
        )


def create_set(data: MeterSetInput, actor_id):
    meters_payload = _payload_meters(data)
    syncs_payload = _payload_syncs(data.time_syncs)
    known_meters = {meter["meter_id"] for meter in meters_payload}
    unknown = [item["meter_id"] for item in syncs_payload if item["meter_id"] not in known_meters]
    if unknown:
        raise Problem(422, "unknown_meter", f"Time-sync record names unknown meter(s): {sorted(set(unknown))}.")
    parameters = data.parameters.model_dump()
    checksum = _checksum(meters_payload, syncs_payload, parameters)
    params = Parameters.model_validate(parameters)

    with pool.connection() as conn:
        if meter_sets.by_name(conn, data.name) is not None:
            raise Problem(409, "meter_set_name_conflict", "That meter-set name is already used.")
        result = _run_domain(meters_payload, syncs_payload, params)
        record = meter_sets.create_set(conn, data.name, parameters, checksum, actor_id)
        meter_set_id = record["id"]
        meter_sets.replace_logs(conn, meter_set_id, meters.normalize_meters(meters_payload))
        for sync in data.time_syncs:
            time_sync.add_sync(conn, meter_set_id, sync.model_dump(), actor_id)
        meter_sets.update_result(conn, meter_set_id, result)
        _apply_notices(conn, meter_set_id, result, actor_id)
        audit.record(
            conn, actor_id, "meter_set.created", meter_set_id,
            {"name": data.name, "state": result["status"], "reason": result.get("reason")},
        )
        saved = meter_sets.retrieve(conn, meter_set_id)
    return saved


def _recompute_locked(conn, meter_set_id, actor_id, action):
    record = meter_sets.retrieve(conn, meter_set_id, lock=True)
    if record is None:
        raise Problem(404, "meter_set_missing", "Meter set was not found.")
    parameters = Parameters.model_validate(record["parameters"])
    meters_payload = [dict(row) for row in meter_sets.logs(conn, meter_set_id)]
    syncs_payload = _active_syncs_payload(conn, meter_set_id)
    result = _run_domain(meters_payload, syncs_payload, parameters)
    meter_sets.update_result(conn, meter_set_id, result)
    _apply_notices(conn, meter_set_id, result, actor_id)
    audit.record(
        conn, actor_id, action, meter_set_id,
        {"state": result["status"], "reason": result.get("reason")},
    )
    return meter_sets.retrieve(conn, meter_set_id)


def replace_sync(meter_set_id, data: TimeSyncReplacement, actor_id):
    replacement = data.replacement
    with pool.connection() as conn:
        record = meter_sets.retrieve(conn, meter_set_id, lock=True)
        if record is None:
            raise Problem(404, "meter_set_missing", "Meter set was not found.")
        known = {row["meter_id"] for row in meter_sets.logs(conn, meter_set_id)}
        if replacement.meter_id not in known:
            raise Problem(422, "unknown_meter", "The time-sync record names an unknown meter.")
        # Late record admitted: supersede the old records, then recompute. Old
        # rows stay in meter_logs and are re-read unchanged for the recompute.
        time_sync.supersede_for_meter(conn, meter_set_id, replacement.meter_id)
        time_sync.add_sync(conn, meter_set_id, replacement.model_dump(), actor_id)
        audit.record(
            conn, actor_id, "time_sync.replaced", meter_set_id,
            {"meter_id": replacement.meter_id, "reason": data.reason},
        )
        return _recompute_locked(conn, meter_set_id, actor_id, "time_sync.recompute")


def detail(meter_set_id):
    with pool.connection() as conn:
        record = meter_sets.retrieve(conn, meter_set_id)
        if record is None:
            raise Problem(404, "meter_set_missing", "Meter set was not found.")
        preview = (record["stitched_rows"] or [])[:5]
        return {**record, "stitched_preview": preview}


def list_sets(limit, offset):
    with pool.connection() as conn:
        return meter_sets.latest(conn, limit, offset)


def notices(meter_set_id):
    with pool.connection() as conn:
        if meter_sets.retrieve(conn, meter_set_id) is None:
            raise Problem(404, "meter_set_missing", "Meter set was not found.")
        return change_notices.list_for_set(conn, meter_set_id)


def sync_history(meter_set_id):
    with pool.connection() as conn:
        if meter_sets.retrieve(conn, meter_set_id) is None:
            raise Problem(404, "meter_set_missing", "Meter set was not found.")
        return time_sync.history(conn, meter_set_id)


def _locked_notice(conn, meter_set_id, notice_id):
    notice = change_notices.retrieve(conn, meter_set_id, notice_id, lock=True)
    if notice is None:
        raise Problem(404, "notice_missing", "Change notice was not found.")
    return notice


def sign_notice(meter_set_id, notice_id, actor_id):
    with pool.connection() as conn:
        notice = _locked_notice(conn, meter_set_id, notice_id)
        try:
            new_state = cn.sign(notice)
        except ValueError as error:
            raise Problem(409, "notice_not_signable", str(error)) from None
        change_notices.set_state(conn, notice_id, new_state, confirmed=True)
        change_notices.add_event(conn, notice_id, meter_set_id, NoticeEvent.SIGNED, actor_id)
        audit.record(conn, actor_id, "notice.signed", notice_id, {"meter_set_id": str(meter_set_id)})
        return change_notices.retrieve(conn, meter_set_id, notice_id)


def request_withdrawal(meter_set_id, notice_id, actor_id):
    with pool.connection() as conn:
        notice = _locked_notice(conn, meter_set_id, notice_id)
        try:
            new_state = cn.request_withdrawal(notice)
        except ValueError as error:
            raise Problem(409, "notice_not_withdrawable", str(error)) from None
        change_notices.set_state(conn, notice_id, new_state)
        change_notices.add_event(
            conn, notice_id, meter_set_id, NoticeEvent.WITHDRAWAL_REQUESTED, actor_id
        )
        audit.record(conn, actor_id, "notice.withdrawal_requested", notice_id, {})
        return change_notices.retrieve(conn, meter_set_id, notice_id)


def _resolve_withdrawal(meter_set_id, notice_id, actor_id, resolver, event, audit_action):
    with pool.connection() as conn:
        # Lock the whole set's notices so a concurrent sign/sync correction and
        # this decision serialise; confirmed_at then reflects who was first.
        all_notices = change_notices.list_for_set(conn, meter_set_id, lock=True)
        if not any(row["id"] == notice_id for row in all_notices):
            raise Problem(404, "notice_missing", "Change notice was not found.")
        try:
            transitions = resolver(all_notices, notice_id)
        except ValueError as error:
            raise Problem(409, "notice_withdrawal_state", str(error)) from None
        for target_id, new_state in transitions.items():
            change_notices.set_state(
                conn, target_id, new_state,
                confirmed=new_state == NoticeState.SIGNED,
            )
            change_notices.add_event(conn, target_id, meter_set_id, event, actor_id,
                                     {"via_notice": str(notice_id)})
        audit.record(conn, actor_id, audit_action, notice_id, {"transitions": transitions})
        return change_notices.retrieve(conn, meter_set_id, notice_id)


def confirm_withdrawal(meter_set_id, notice_id, actor_id):
    return _resolve_withdrawal(
        meter_set_id, notice_id, actor_id,
        cn.confirm_withdrawal, NoticeEvent.WITHDRAWAL_CONFIRMED, "notice.withdrawal_confirmed",
    )


def reject_withdrawal(meter_set_id, notice_id, actor_id):
    return _resolve_withdrawal(
        meter_set_id, notice_id, actor_id,
        cn.reject_withdrawal, NoticeEvent.WITHDRAWAL_REJECTED, "notice.withdrawal_rejected",
    )
