"""Tests for the change-notice lifecycle state machine."""
import pytest

from src.domain import change_notice as cn


def point(slot, start=None, end=None):
    return {
        "boundary_slot": slot,
        "dominant_reading": "cart_inbound_kg",
        "direction": 1,
        "window_start_slot": start if start is not None else slot - 9,
        "window_end_slot": end if end is not None else slot + 8,
        "confirmation_strength": 4.2,
        "confirming_sources": ["A", "B", "__stitched__"],
    }


def notice(notice_id, state, slot, start=None, end=None):
    return {"id": notice_id, "state": state, **point(slot, start, end)}


# ---------------------------------------------------------------- recompute

def test_held_point_becomes_issued_when_stitch_succeeds_without_pending_withdrawal():
    existing = [notice("n1", "held", 90)]
    out = cn.reconcile_on_recompute(existing, [point(90)])
    assert out["transitions"] == {"n1": "issued"}
    assert out["create"] == []


def test_new_consensus_point_is_issued():
    out = cn.reconcile_on_recompute([], [point(90)])
    assert out["transitions"] == {}
    assert len(out["create"]) == 1 and out["create"][0]["state"] == "issued"


def test_unsigned_issued_notice_that_vanishes_is_revoked_directly():
    existing = [notice("n1", "issued", 90)]
    out = cn.reconcile_on_recompute(existing, [point(120)])
    assert out["transitions"] == {"n1": "revoked"}


def test_signed_notice_that_vanishes_waits_for_successor_confirmation():
    existing = [notice("n1", "signed", 90)]
    out = cn.reconcile_on_recompute(existing, [point(120)])
    assert out["transitions"] == {"n1": "withdrawing"}


def test_only_overlapping_new_points_are_withheld_during_pending_withdrawal():
    existing = [notice("old", "withdrawing", 90, start=81, end=98)]
    # 95 overlaps the withdrawing window; 140 is far away and goes out.
    out = cn.reconcile_on_recompute(existing, [point(95, start=86, end=103), point(140)])
    states = {item["boundary_slot"]: item["state"] for item in out["create"]}
    assert states == {95: "withheld", 140: "issued"}


def test_suspension_sends_nothing_and_keeps_live_notices():
    existing = [notice("n1", "issued", 90), notice("n2", "signed", 120)]
    out = cn.reconcile_on_suspend(existing)
    assert out == {"transitions": {}, "create": []}


def test_locked_states_are_never_reconciled_away():
    existing = [
        notice("r", "revoked", 90),
        notice("w", "withdrawing", 90),
        notice("h", "withheld", 90),
    ]
    out = cn.reconcile_on_recompute(existing, [point(90)])
    assert out["transitions"] == {}


# ------------------------------------------------------------- sign/withdraw

def test_sign_only_allowed_from_issued():
    assert cn.sign(notice("n1", "issued", 90)) == "signed"
    for state in ("held", "signed", "withdrawing", "revoked", "withheld"):
        with pytest.raises(ValueError):
            cn.sign(notice("n1", state, 90))


def test_withdrawal_request_only_from_signed():
    assert cn.request_withdrawal(notice("n1", "signed", 90)) == "withdrawing"
    for state in ("issued", "held", "withdrawing", "revoked", "withheld"):
        with pytest.raises(ValueError):
            cn.request_withdrawal(notice("n1", state, 90))


def test_blocked_withheld_is_released_once_its_blocker_is_gone():
    existing = [
        notice("old", "withdrawing", 90, start=81, end=98),
        notice("blocked", "withheld", 95, start=86, end=103),
    ]
    transitions = cn.confirm_withdrawal(existing, "old")
    assert transitions == {"old": "revoked", "blocked": "issued"}


def test_a_withheld_point_stays_held_while_another_withdrawing_window_remains():
    existing = [
        notice("old1", "withdrawing", 90, start=81, end=98),
        notice("old2", "withdrawing", 150, start=141, end=158),
        notice("blocked", "withheld", 95, start=86, end=103),  # overlaps old1 only
    ]
    transitions = cn.confirm_withdrawal(existing, "old2")  # old1 still blocks
    assert transitions == {"old2": "revoked"}
    assert "blocked" not in transitions


def test_reject_withdrawal_restores_signed_and_keeps_withheld_blocked():
    existing = [
        notice("old", "withdrawing", 90, start=81, end=98),
        notice("blocked", "withheld", 95, start=86, end=103),
    ]
    transitions = cn.reject_withdrawal(existing, "old")
    assert transitions == {"old": "signed"}
    assert "blocked" not in transitions  # window still overlaps the restored notice


def test_confirm_unknown_or_wrong_state_rejected():
    existing = [notice("n1", "signed", 90)]
    with pytest.raises(ValueError):
        cn.confirm_withdrawal(existing, "n1")
    with pytest.raises(ValueError):
        cn.confirm_withdrawal(existing, "missing")
