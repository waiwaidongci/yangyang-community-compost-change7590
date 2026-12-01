"""Consensus rules with three meters and coverage edge cases."""
from types import SimpleNamespace

import numpy as np
import pytest

from src.domain import meters
from src.domain.meters import SuspendError


PARAMS = SimpleNamespace(window_slots=9)


def make_meter(meter_id, local_hi, offset, seed, step_canon):
    rng = np.random.default_rng(seed)
    rows = []
    for local in range(1, local_hi + 1):
        canon = local + offset
        rows.append({
            "id": f"{meter_id}-{local:03d}", "slot": local,
            "shed_air_c": 16.0, "shed_rh_pct": 50.0,
            "cart_inbound_kg": round(
                (50.0 if canon >= step_canon else 25.0) + rng.normal(0, 0.3), 4
            ),
        })
    return {"meter_id": meter_id, "allowed_offsets": [offset], "rows": rows}


def three_meters(step_canon=55):
    # All meters span well past the step on both sides so the canonical window
    # around the boundary is fully covered by every source.
    a = make_meter("A", 120, 0, 1, step_canon)        # canonical 1..120
    b = make_meter("B", 100, 29, 2, step_canon)       # canonical 30..129
    c = make_meter("C", 90, 39, 3, step_canon)        # canonical 40..129
    syncs = [
        {"meter_id": "A", "local_slot": 1, "reference_slot": 1},
        {"meter_id": "B", "local_slot": 1, "reference_slot": 30},
        {"meter_id": "C", "local_slot": 1, "reference_slot": 40},
    ]
    return [a, b, c], syncs


def test_three_meter_consensus_requires_all_three_plus_stitched():
    data, syncs = three_meters()
    result = meters.recompute(data, syncs, PARAMS)
    assert result["status"] == "stitched"
    consensus = result["consensus"]
    assert len(consensus) == 1
    point = consensus[0]
    # All four sources land on one shared slot, channel and direction.
    slots = {b["boundary_slot"] for b in result["boundaries"]}
    assert slots == {point["boundary_slot"]}
    assert point["dominant_reading"] == "cart_inbound_kg" and point["direction"] == 1
    assert abs(point["boundary_slot"] - 55) <= PARAMS.window_slots
    assert set(point["confirming_sources"]) == {"A", "B", "C", "__stitched__"}


def test_one_meter_missing_the_step_breaks_consensus():
    data, syncs = three_meters()
    # Flatten the step only in meter C: it covers the range but never moves.
    for row in data[2]["rows"]:
        row["cart_inbound_kg"] = 25.0
    result = meters.recompute(data, syncs, PARAMS)
    detected_sources = {
        b["meter_id"] for b in result["boundaries"] if b["dominant_reading"] == "cart_inbound_kg"
    }
    assert "C" not in detected_sources
    assert result["consensus"] == []


def test_anchorless_sync_with_multiple_permitted_offsets_suspends_when_ambiguous():
    data, _ = three_meters()
    # Give meter A two offsets that both produce a continuous union: ambiguous.
    data[0]["allowed_offsets"] = [0, 1]
    anchorless = [
        {"meter_id": "A", "local_slot": None, "reference_slot": None},
        {"meter_id": "B", "local_slot": 1, "reference_slot": 30},
        {"meter_id": "C", "local_slot": 1, "reference_slot": 40},
    ]
    with pytest.raises(SuspendError, match="ambiguous_alignment"):
        meters.recompute(data, anchorless, PARAMS)


def test_single_meter_still_requires_stitched_and_itself():
    meter = make_meter("S", 120, 0, 9, step_canon=60)
    syncs = [{"meter_id": "S", "local_slot": 1, "reference_slot": 1}]
    result = meters.recompute([meter], syncs, PARAMS)
    assert result["status"] == "stitched"
    assert result["offsets"] == {"S": 0}
    assert len(result["consensus"]) == 1
    assert set(result["consensus"][0]["confirming_sources"]) == {"S", "__stitched__"}


def test_step_inside_no_common_complete_window_suspends():
    # Shrink meter A so its window-complete boundary range never reaches the
    # step the other meters see near slot 64. With no boundary whose full
    # window is covered by every meter, same-slot consensus is impossible and
    # the batch must hang rather than emit a partial handoff.
    data, syncs = three_meters(step_canon=64)
    data[0] = make_meter("A", 30, 0, 1, step_canon=64)  # A only covers 1..30
    # The logs still tile a continuous union, but A cannot see slot 64 at all.
    with pytest.raises(meters.SuspendError):
        meters.recompute(data, syncs, PARAMS)


def test_meter_missing_step_region_still_tiles_but_never_agrees():
    # A ends before the step region; B and C detect it, A cannot. The union may
    # still be continuous, but A contributes no boundary there, so the strict
    # all-source consensus stays empty (no partial handoff).
    data, syncs = three_meters(step_canon=80)
    data[0] = make_meter("A", 60, 0, 1, step_canon=80)  # A covers 1..60 only
    result = meters.recompute(data, syncs, PARAMS)
    sources_at_step = {
        b["meter_id"] for b in result["boundaries"] if b["boundary_slot"] >= 70
    }
    assert "A" not in sources_at_step
    assert result["consensus"] == []
