"""End-to-end workflow rules driven purely through the domain functions.

This mirrors the exact call sequence the service layer performs across several
recomputes, so the stateful rules (suspend -> corrected sync -> handoff -> sign
-> withdraw -> withhold -> confirm -> release) are verifiable without a DB.
"""
from types import SimpleNamespace

import numpy as np

from src.domain import change_notice as cn
from src.domain import meters
from src.domain.meters import SuspendError


PARAMS = SimpleNamespace(window_slots=9)


def readings(canonical_slot, rng):
    stepped = canonical_slot >= 90
    return {
        "shed_air_c": round(16.0 + rng.normal(0, 0.2), 4),
        "shed_rh_pct": round(50.0 + rng.normal(0, 0.5), 4),
        "cart_inbound_kg": round((45.0 if stepped else 30.0) + rng.normal(0, 0.4), 4),
    }


def two_meters(offset_b):
    rng_a = np.random.default_rng(7)
    a = [
        {"id": f"a-{i:03d}", "slot": i, **readings(i, rng_a)}
        for i in range(1, 101)
    ]
    rng_b = np.random.default_rng(11)
    b = [
        {"id": f"b-{local:03d}", "slot": local, **readings(local + offset_b, rng_b)}
        for local in range(1, 82)
    ]
    return [
        {"meter_id": "A", "allowed_offsets": [0], "rows": a},
        {"meter_id": "B", "allowed_offsets": [70, 79, 80], "rows": b},
    ]


class InMemoryWorkflow:
    """Minimal stand-in for the change_notices table + service transitions."""

    def __init__(self):
        self.notices = {}
        self._seq = 0

    def _key(self, spec):
        return (spec["boundary_slot"], spec["dominant_reading"], spec["direction"])

    def apply(self, result):
        existing = list(self.notices.values())
        if result["status"] == "suspended":
            plan = cn.reconcile_on_suspend(existing)
        else:
            plan = cn.reconcile_on_recompute(existing, result["consensus"])
        for notice_id, state in plan["transitions"].items():
            self.notices[notice_id]["state"] = state
        for spec in plan["create"]:
            state = spec.pop("state")
            self._seq += 1
            notice_id = f"n{self._seq}"
            self.notices[notice_id] = {"id": notice_id, "state": state, **spec}

    def states(self):
        return {n["id"]: n["state"] for n in self.notices.values()}

    def by_slot(self, slot):
        return next(n for n in self.notices.values() if n["boundary_slot"] == slot)


def test_full_lifecycle_from_suspension_to_release():
    flow = InMemoryWorkflow()

    # 1. A sync that demands an offset the meter does not permit cannot stitch,
    #    so the batch is suspended and nothing is sent.
    impossible_sync = [{"meter_id": "B", "local_slot": 1, "reference_slot": 96}]
    try:
        meters.recompute(two_meters(79), impossible_sync, PARAMS)
        assert False, "expected suspension"
    except SuspendError as error:
        assert error.reason == "no_offset_satisfies_sync"
    flow.apply({"status": "suspended", "consensus": [], "boundaries": []})
    assert flow.states() == {}  # nothing sent while it cannot be stitched.

    # 2. Late, admitted time-sync correction pins the real offset 79 -> stitches.
    good_sync = [{"meter_id": "B", "local_slot": 1, "reference_slot": 80}]
    result = meters.recompute(two_meters(79), good_sync, PARAMS)
    assert result["status"] == "stitched"
    flow.apply(result)
    step_slot = result["consensus"][0]["boundary_slot"]
    step = flow.by_slot(step_slot)
    assert step["state"] == "issued"
    assert set(step["confirming_sources"]) == {"A", "B", "__stitched__"}

    # 3. Outgoing officer signs the handoff notice.
    step["state"] = cn.sign(step)
    assert flow.by_slot(step_slot)["state"] == "signed"

    # 4. A further correction flattens the weight signal, so the consensus point
    #    disappears on recompute.
    shifted = two_meters(79)
    for meter in shifted:
        for row in meter["rows"]:
            row["cart_inbound_kg"] = 30.0
    flat = meters.recompute(shifted, good_sync, PARAMS)
    assert all(point["boundary_slot"] != step_slot for point in flat["consensus"])
    flow.apply(flat)
    assert flow.by_slot(step_slot)["state"] == "withdrawing"  # signed -> awaits successor

    # 5. While withdrawal is pending, a new overlapping point is only withheld.
    pending = list(flow.notices.values())
    nearby = {
        "boundary_slot": step_slot + 2,
        "dominant_reading": "cart_inbound_kg", "direction": 1,
        "window_start_slot": step["window_start_slot"],
        "window_end_slot": step["window_end_slot"],
        "confirmation_strength": 3.5, "confirming_sources": ["A", "B", "__stitched__"],
    }
    plan = cn.reconcile_on_recompute(pending, [nearby])
    assert plan["create"][0]["state"] == "withheld"

    # 6. Successor confirms withdrawal: old notice revoked, withheld point released.
    old_id = flow.by_slot(step_slot)["id"]
    flow.apply({"status": "stitched", "consensus": [nearby]})  # creates it withheld
    withheld_id = flow.by_slot(nearby["boundary_slot"])["id"]
    assert flow.notices[withheld_id]["state"] == "withheld"
    transitions = cn.confirm_withdrawal(list(flow.notices.values()), old_id)
    for notice_id, state in transitions.items():
        flow.notices[notice_id]["state"] = state
    assert flow.notices[old_id]["state"] == "revoked"
    assert flow.notices[withheld_id]["state"] == "issued"


def test_concurrent_sign_and_sync_correction_resolved_by_confirmation_order():
    # A signed notice exists; a recompute then invalidates it. The service row
    # locks serialise the two, and the signed flag decides the withdrawal path
    # (withdrawing) rather than an outright revoke.
    flow = InMemoryWorkflow()
    sync = [{"meter_id": "B", "local_slot": 1, "reference_slot": 80}]
    result = meters.recompute(two_meters(79), sync, PARAMS)
    flow.apply(result)
    step_slot = result["consensus"][0]["boundary_slot"]
    notice = flow.by_slot(step_slot)
    notice["state"] = cn.sign(notice)  # sign wins the race first

    shifted = two_meters(79)
    for meter in shifted:
        for row in meter["rows"]:
            row["cart_inbound_kg"] = 30.0
    flow.apply(meters.recompute(shifted, sync, PARAMS))
    # Because it was signed before the correction, it must wait for confirmation.
    assert flow.by_slot(step_slot)["state"] == "withdrawing"

    # Had the correction landed before any signature, an unsigned issued notice
    # would instead be revoked outright.
    flow2 = InMemoryWorkflow()
    flow2.apply(result)
    unsigned = flow2.by_slot(step_slot)
    assert unsigned["state"] == "issued"
    flow2.apply(meters.recompute(shifted, sync, PARAMS))
    assert flow2.by_slot(step_slot)["state"] == "revoked"
