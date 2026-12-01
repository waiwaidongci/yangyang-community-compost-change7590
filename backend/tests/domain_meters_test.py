"""Tests for multi-meter alignment, stitching and consensus change points."""
from types import SimpleNamespace

import numpy as np
import pytest

from src.domain import meters
from src.domain.meters import SuspendError


PARAMS = SimpleNamespace(window_slots=9)
STEP_SLOT = 90  # canonical slot where the inbound weight jumps.


def _reading(canonical_slot, rng, delta=0.0):
    stepped = canonical_slot >= STEP_SLOT
    return {
        "shed_air_c": round(16.0 + rng.normal(0, 0.2), 4),
        "shed_rh_pct": round(50.0 + rng.normal(0, 0.5), 4),
        "cart_inbound_kg": round((45.0 if stepped else 30.0) + rng.normal(0, 0.4) + delta, 4),
    }


def build_meters(offset_b=79, allowed_b=(79,), extra_step_slot=None):
    """Two meters overlapping on canonical slots 80..100.

    Meter A covers canonical 1..100 (offset 0). Meter B keeps local slots
    1..81 and is shifted by ``offset_b``; at the default it covers canonical
    80..160, so its offset is 79.
    """
    rng = np.random.default_rng(7)
    rows_a = []
    for canonical in range(1, 101):
        rows_a.append({"id": f"a-{canonical:03d}", "slot": canonical, **_reading(canonical, rng)})

    rng = np.random.default_rng(11)
    rows_b = []
    for local in range(1, 82):
        canonical = local + offset_b
        rows_b.append({"id": f"b-{local:03d}", "slot": local, **_reading(canonical, rng)})

    if extra_step_slot is not None:
        for row in rows_a:
            if row["slot"] >= extra_step_slot:
                row["shed_air_c"] = round(row["shed_air_c"] + 6.0, 4)

    return [
        {"meter_id": "A", "allowed_offsets": [0], "rows": rows_a},
        {"meter_id": "B", "allowed_offsets": list(allowed_b), "rows": rows_b},
    ]


SYNCS = [
    {"meter_id": "A", "local_slot": 5, "reference_slot": 5},
    {"meter_id": "B", "local_slot": 1, "reference_slot": 80},
]


def test_admissible_offset_is_pinned_by_sync_anchor():
    normalized = meters.normalize_meters(build_meters(allowed_b=(70, 79, 80)))
    meter_b = next(m for m in normalized if m["meter_id"] == "B")
    assert meters.admissible_offsets(meter_b, SYNCS) == [79]


def test_admissible_offset_without_anchor_returns_all_permitted():
    normalized = meters.normalize_meters(build_meters(allowed_b=(70, 79, 80)))
    meter_b = next(m for m in normalized if m["meter_id"] == "B")
    anchorless = [{"meter_id": "B", "local_slot": None, "reference_slot": None}]
    assert meters.admissible_offsets(meter_b, anchorless) == [70, 79, 80]


def test_sync_demands_offset_that_is_not_permitted_suspends():
    normalized = meters.normalize_meters(build_meters(allowed_b=(70, 78, 80)))
    meter_b = next(m for m in normalized if m["meter_id"] == "B")
    assert meters.admissible_offsets(meter_b, SYNCS) == []
    with pytest.raises(SuspendError, match="no_offset_satisfies_sync"):
        meters.recompute(normalized, SYNCS, PARAMS)


def test_stitch_builds_one_continuous_log_with_averaged_overlap():
    data = build_meters()
    result = meters.recompute(data, SYNCS, PARAMS)
    assert result["status"] == "stitched"
    assert result["offsets"] == {"A": 0, "B": 79}
    slots = [row["slot"] for row in result["stitched_rows"]]
    assert slots == list(range(1, 161))  # gap-free, duplicate-free 1..160.

    def source_value(meter_id, observation_id, field):
        meter = next(m for m in data if m["meter_id"] == meter_id)
        return next(row[field] for row in meter["rows"] if row["id"] == observation_id)

    overlap = result["provenance"][85]
    assert {source["meter_id"] for source in overlap["sources"]} == {"A", "B"}
    assert overlap["source_count"] == 2
    # Same canonical slot averaged across the two meter readings.
    row = next(row for row in result["stitched_rows"] if row["slot"] == 85)
    source_values = [
        source_value(source["meter_id"], source["id"], "cart_inbound_kg")
        for source in overlap["sources"]
    ]
    assert row["cart_inbound_kg"] == round(sum(source_values) / len(source_values), 6)

    single = result["provenance"][20]
    assert single["source_count"] == 1 and single["sources"][0]["meter_id"] == "A"


def test_gap_between_meters_suspends():
    # Offset 110 starts meter B at canonical 111, leaving slots 101..110 empty.
    broken = build_meters(offset_b=110, allowed_b=(110,))
    syncs = [{"meter_id": "B", "local_slot": 1, "reference_slot": 111}]
    with pytest.raises(SuspendError, match="no_continuous_alignment"):
        meters.recompute(broken, syncs, PARAMS)


def test_ambiguous_single_meter_without_anchor_suspends():
    rng = np.random.default_rng(3)
    rows = [
        {"id": f"s-{i:03d}", "slot": i, **_reading(i, rng)}
        for i in range(1, 50)
    ]
    lone = [{"meter_id": "S", "allowed_offsets": [0, 1], "rows": rows}]
    with pytest.raises(SuspendError, match="ambiguous_alignment"):
        meters.recompute(lone, [{"meter_id": "S", "local_slot": None, "reference_slot": None}], PARAMS)


def test_consensus_requires_every_meter_and_stitched_same_slot_channel_direction():
    result = meters.recompute(build_meters(), SYNCS, PARAMS)
    # Every source must land on the identical slot, channel and direction.
    slots = {b["boundary_slot"] for b in result["boundaries"]}
    channels = {b["dominant_reading"] for b in result["boundaries"]}
    directions = {b["direction"] for b in result["boundaries"]}
    assert len(slots) == 1 and channels == {"cart_inbound_kg"} and directions == {1}
    consensus_slot = next(iter(slots))
    # The shared slot sits within one window of the physical step at slot 90.
    assert abs(consensus_slot - STEP_SLOT) <= PARAMS.window_slots
    point = next(p for p in result["consensus"] if p["boundary_slot"] == consensus_slot)
    assert set(point["confirming_sources"]) == {"A", "B", "__stitched__"}


def test_change_seen_by_one_meter_only_is_not_consensus():
    # Add an air-temperature step inside the common window but only in meter A.
    # B and the averaged stitched log never show it, so it cannot reach consensus.
    data = build_meters(extra_step_slot=85)
    result = meters.recompute(data, SYNCS, PARAMS)
    air = [b for b in result["boundaries"] if b["dominant_reading"] == "shed_air_c"]
    air_sources = {b["meter_id"] for b in air}
    assert "A" in air_sources and meters.STITCHED_SOURCE not in air_sources
    assert all(point["dominant_reading"] != "shed_air_c" for point in result["consensus"])


def test_non_consecutive_local_slots_suspend():
    data = build_meters()
    data[0]["rows"].pop(10)  # open a gap inside meter A.
    with pytest.raises(SuspendError, match="meter_slots_not_consecutive"):
        meters.recompute(data, SYNCS, PARAMS)


def test_duplicate_meter_id_suspends():
    data = build_meters()
    data[1]["meter_id"] = "A"
    with pytest.raises(SuspendError, match="duplicate_meter_id"):
        meters.recompute(data, SYNCS, PARAMS)


def test_no_window_complete_common_region_suspends():
    # Two contiguous but non-overlapping short meters leave no boundary whose
    # full window is covered by both, so same-slot consensus is impossible.
    def make(meter_id, offset, count, seed):
        rng = np.random.default_rng(seed)
        return {
            "meter_id": meter_id, "allowed_offsets": [offset],
            "rows": [
                {"id": f"{meter_id}-{i:03d}", "slot": i,
                 "shed_air_c": 16.0, "shed_rh_pct": 50.0,
                 "cart_inbound_kg": round(30.0 + rng.normal(0, 0.3), 4)}
                for i in range(1, count + 1)
            ],
        }
    meters_payload = [make("A", 0, 20, 1), make("B", 20, 20, 2)]
    syncs = [
        {"meter_id": "A", "local_slot": 1, "reference_slot": 1},
        {"meter_id": "B", "local_slot": 1, "reference_slot": 21},
    ]
    with pytest.raises(SuspendError, match="no_common_complete_window"):
        meters.recompute(meters_payload, syncs, PARAMS)


def test_peak_picker_returns_empty_when_nothing_exceeds_threshold():
    scores = np.zeros(30)
    present = np.ones(30, dtype=bool)
    assert meters._peak_indices(scores, PARAMS.window_slots, present, set(range(30))) == []
