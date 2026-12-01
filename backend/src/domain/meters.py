"""Multi-meter log alignment after a meter swap.

A shed can run through several physical meters ("套"). Each meter numbers its
own slots from a local counter, so overlapping logs disagree on slot numbers
after the swap. A time-synchronisation record ("对时记录") says which local
slot of a meter corresponds to which canonical slot, and each meter declares
the whole-slot offsets it physically permits.

The rules implemented here are deliberately pure so they can be unit-tested
without a database:

* try every permitted whole-slot offset for each meter;
* an alignment is only kept when every time-sync anchor is satisfied and the
  mapped logs tile one gap-free canonical sequence;
* readings for the same canonical slot from several meters are averaged;
* every detector runs in one shared canonical-slot frame, so a physical step is
  scored at the identical slot in every meter; a change point is only handed
  over when every meter set *and* the stitched log detect the same slot, the
  same dominant channel and the same direction;
* anything that cannot be stitched or that is ambiguous is suspended.
"""
from itertools import product

import numpy as np

from src.domain import algorithm
from src.domain.numeric import number


SIGNALS = algorithm.SIGNALS
DETECTION_THRESHOLD = algorithm.DETECTION_THRESHOLD
CONFIRM_THRESHOLD = algorithm.CONFIRM_THRESHOLD
SCALE_FLOORS = algorithm.SCALE_FLOORS
STITCHED_SOURCE = "__stitched__"

# Guard rails so an open-ended "permitted offsets" list cannot turn alignment
# into an unbounded search. These are workflow safeguards, not domain limits.
MAX_COMBINATIONS = 20_000
MAX_STITCHED_ROWS = 5_000


class SuspendError(ValueError):
    """Raised when the logs cannot be stitched and the batch must hang."""

    def __init__(self, reason, detail=None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail or {}


def normalize_meters(meters):
    """Validate and order each meter's local readings without mutating input."""
    normalized = []
    if not meters:
        raise SuspendError("no_meters", {"meters": 0})
    for meter in meters:
        meter_id = str(meter["meter_id"])
        offsets = sorted({int(value) for value in meter["allowed_offsets"]})
        if not offsets:
            raise SuspendError("no_permitted_offsets", {"meter_id": meter_id})
        rows = sorted((dict(row) for row in meter["rows"]), key=lambda row: row["slot"])
        slots = [row["slot"] for row in rows]
        if len({row["id"] for row in rows}) != len(rows):
            raise SuspendError("duplicate_observation_id", {"meter_id": meter_id})
        if any(right != left + 1 for left, right in zip(slots, slots[1:])):
            raise SuspendError("meter_slots_not_consecutive", {"meter_id": meter_id})
        normalized.append({"meter_id": meter_id, "allowed_offsets": offsets, "rows": rows})
    identifiers = [meter["meter_id"] for meter in normalized]
    if len(set(identifiers)) != len(identifiers):
        raise SuspendError("duplicate_meter_id", {"meter_ids": identifiers})
    return normalized


def admissible_offsets(meter, syncs):
    """Whole-slot offsets that satisfy this meter's time-sync anchors.

    The offset is added to a local slot to reach the canonical slot. With a
    reference slot and a local slot fixed, only one whole-slot offset matches.
    A sync without an anchor simply requires the offset to be permitted.
    """
    candidates = set(meter["allowed_offsets"])
    for sync in syncs:
        if sync.get("meter_id") != meter["meter_id"]:
            continue
        local = sync.get("local_slot")
        reference = sync.get("reference_slot")
        if local is not None and reference is not None:
            candidates &= {int(reference) - int(local)}
        # An anchor-less sync imposes no further constraint beyond permission.
    return sorted(candidates)


def lay_out(meter, offset):
    """Map a meter's rows onto canonical slots for one candidate offset."""
    return [
        {**row, "canonical_slot": int(row["slot"]) + int(offset)}
        for row in meter["rows"]
    ]


def _continuous(canonical_slots):
    ordered = sorted(canonical_slots)
    if any(slot < 1 or slot > 99_999 for slot in ordered):
        return False
    return ordered == list(range(ordered[0], ordered[-1] + 1))


def solve_alignment(meters, syncs):
    """Return the unique valid ``(offset_by_meter, laid_out_rows)`` alignment."""
    option_sets = []
    for meter in meters:
        options = admissible_offsets(meter, syncs)
        if not options:
            raise SuspendError(
                "no_offset_satisfies_sync",
                {"meter_id": meter["meter_id"], "permitted": meter["allowed_offsets"]},
            )
        option_sets.append([(meter, offset) for offset in options])

    combinations = 1
    for options in option_sets:
        combinations *= len(options)
    if combinations > MAX_COMBINATIONS:
        raise SuspendError("alignment_search_too_large", {"combinations": combinations})

    valid = []
    for choice in product(*option_sets):
        laid_out = []
        covered = []
        for meter, offset in choice:
            mapped = lay_out(meter, offset)
            laid_out.append((meter, offset, mapped))
            # Within one meter the fixed offset of consecutive local slots stays
            # unique; cross-meter overlap is expected and is averaged downstream.
            covered.extend(row["canonical_slot"] for row in mapped)
        if not _continuous(set(covered)):
            continue  # The mapped logs leave a hole in the canonical sequence.
        offset_map = {meter["meter_id"]: offset for meter, offset in choice}
        valid.append((offset_map, laid_out))

    if not valid:
        raise SuspendError("no_continuous_alignment", {"meters": [m["meter_id"] for m in meters]})
    if len(valid) > 1:
        raise SuspendError(
            "ambiguous_alignment",
            {"candidate_offsets": [offsets for offsets, _ in valid]},
        )
    return valid[0]


def stitch_rows(laid_out):
    """Average same-slot readings across meters into one continuous log."""
    by_slot = {}
    for meter, _offset, mapped in laid_out:
        for row in mapped:
            slot = row["canonical_slot"]
            bucket = by_slot.setdefault(
                slot, {"slot": slot, "sources": [], "signals": {field: [] for field in SIGNALS}}
            )
            bucket["sources"].append({"meter_id": meter["meter_id"], "id": row["id"]})
            for field in SIGNALS:
                bucket["signals"][field].append(float(row[field]))

    stitched = []
    provenance = {}
    for slot in sorted(by_slot):
        bucket = by_slot[slot]
        stitched.append({
            "id": f"stitched-{slot:05d}",
            "slot": slot,
            **{
                field: number(sum(bucket["signals"][field]) / len(bucket["signals"][field]))
                for field in SIGNALS
            },
        })
        provenance[slot] = {
            "source_count": len(bucket["sources"]),
            "sources": bucket["sources"],
        }
    if len(stitched) > MAX_STITCHED_ROWS:
        raise SuspendError("stitched_log_too_large", {"rows": len(stitched)})
    return stitched, provenance


def _scales(values, present, scout_mask):
    steps = np.diff(values[present & scout_mask], axis=0)
    centered = steps - np.nanmedian(steps, axis=0)
    return np.maximum(1.4826 * np.nanmedian(np.abs(centered), axis=0), SCALE_FLOORS)


def _contrasts(values, present, scout_mask, width, scales):
    """Discovery/hold-out contrasts at every fully-covered canonical boundary."""
    last = values.shape[0] - 1
    first = int(np.argmax(present))
    discovery = np.zeros_like(values)
    confirmation = np.zeros_like(values)
    for boundary in range(max(width, first), min(last - width + 1, last) + 1):
        previous = slice(boundary - width, boundary)
        following = slice(boundary, boundary + width)
        if not (present[previous].all() and present[following].all()):
            continue  # A window must be fully covered by this source.
        left, right = values[previous], values[following]
        discovery[boundary] = (
            np.median(right[scout_mask[following]], axis=0)
            - np.median(left[scout_mask[previous]], axis=0)
        ) / scales
        confirmation[boundary] = (
            np.median(right[~scout_mask[following]], axis=0)
            - np.median(left[~scout_mask[previous]], axis=0)
        ) / scales
    return discovery, confirmation, first


def _peak_indices(scores, width, present, eligible=None):
    """Locate one deterministic boundary slot per above-threshold plateau.

    Median contrasts form a near-flat high-score plateau across a step, so a
    plain argmax lets independent per-meter noise move the chosen slot by a
    position and break same-slot consensus. We instead take the
    intensity-weighted centroid of each connected above-threshold run: it uses
    the whole plateau shape, is invariant to single-slot noise, and resolves to
    the same slot for every meter observing the same physical step. Only
    ``eligible`` slots (boundaries whose full window is covered by every source)
    are considered, so coverage-edge truncation cannot bias one meter. Runs
    closer than one window describe the same change and collapse.
    """
    eligible = set(eligible) if eligible is not None else None
    above = [
        int(index)
        for index in np.flatnonzero(scores >= DETECTION_THRESHOLD)
        if present[index] and (eligible is None or index in eligible)
    ]
    runs = []
    for index in above:
        if runs and index - runs[-1][-1] == 1:
            runs[-1].append(index)
        else:
            runs.append([index])
    accepted = []
    for run in runs:
        indices = np.asarray(run, dtype=float)
        weights = scores[run]
        candidate = int(round(float((indices * weights).sum() / weights.sum())))
        if all(abs(previous - candidate) >= width for previous in accepted):
            accepted.append(candidate)
    return sorted(accepted)


def _pick_boundaries(source_id, values, present, scout_mask, width, scales,
                     local_slot=None, eligible=None):
    discovery, confirmation, first = _contrasts(values, present, scout_mask, width, scales)
    scores = np.linalg.norm(discovery, axis=1)
    boundaries = []
    for index in _peak_indices(scores, width, present, eligible):
        if index < first:
            continue
        primary = int(np.argmax(np.abs(discovery[index])))
        confirmed = (
            np.linalg.norm(confirmation[index]) >= CONFIRM_THRESHOLD
            and abs(confirmation[index, primary]) >= 1.0
            and np.sign(discovery[index, primary]) == np.sign(confirmation[index, primary])
        )
        boundaries.append({
            "meter_id": source_id,
            "local_boundary_slot": int((local_slot or {}).get(index, index)),
            "boundary_slot": int(index),
            "window_start_slot": int(index - width),
            "window_end_slot": int(index + width - 1),
            "dominant_reading": SIGNALS[primary],
            "direction": int(np.sign(discovery[index, primary])),
            "confirmation_strength": number(np.linalg.norm(confirmation[index])),
            "confirmed": bool(confirmed),
        })
    return boundaries


def _frame(extent):
    """One canonical array, one presence mask and one scout split for all."""
    values = np.full((extent + 1, len(SIGNALS)), np.nan)
    present = np.zeros(extent + 1, dtype=bool)
    # Index 0 is unused; the scout rule mirrors the standalone algorithm.
    scout_mask = (np.arange(extent + 1) % 3) != 1
    return values, present, scout_mask


def recompute(meters, syncs, params):
    """Stitch the logs and derive the consensus change points.

    Raises :class:`SuspendError` when alignment is impossible or ambiguous; the
    caller turns that into a suspended batch rather than a handoff. Every
    detector shares one canonical-slot frame, scout/hold-out split and index
    origin, so a physical step is evaluated at the identical boundary slot
    everywhere.
    """
    meters = normalize_meters(meters)
    offsets, laid_out = solve_alignment(meters, syncs)
    stitched, provenance = stitch_rows(laid_out)
    width = params.window_slots

    extent = stitched[-1]["slot"]  # Gap-free stitched log defines canonical 1..N.
    if extent < 3 * width:
        raise SuspendError("insufficient_stitched_rows", {"rows": extent, "window_slots": width})

    # Same-slot consensus is only meaningful where every source has a complete
    # left/right window. Restricting every detector (including each meter) to
    # this common window-complete region keeps the centroid rule on identical
    # plateaus everywhere; a step only one meter covers cannot be handed over
    # anyway, so excluding it here loses no eligible change point.
    complete_sets = []
    for meter in meters:
        offset = offsets[meter["meter_id"]]
        covered = {int(row["slot"]) + offset for row in meter["rows"]}
        complete_sets.append({
            slot for slot in covered
            if all(slot + delta in covered for delta in range(-width, width))
        })
    eligible = set.intersection(*complete_sets) if complete_sets else set()
    if not eligible:
        raise SuspendError(
            "no_common_complete_window",
            {"window_slots": width, "meters": [meter["meter_id"] for meter in meters]},
        )

    all_boundaries = []
    per_meter_scales = {}
    for meter in meters:
        values, present, scout_mask = _frame(extent)
        local_slot = {}
        offset = offsets[meter["meter_id"]]
        for row in meter["rows"]:
            slot = int(row["slot"]) + offset
            values[slot] = [row[field] for field in SIGNALS]
            present[slot] = True
            local_slot[slot] = row["slot"]
        try:
            scales = _scales(values, present, scout_mask)
            boundaries = _pick_boundaries(
                meter["meter_id"], values, present, scout_mask, width, scales,
                local_slot, eligible,
            )
        except ValueError as error:
            # A meter that cannot be scored cannot confirm anything: no consensus.
            raise SuspendError("meter_not_scoreable", {meter["meter_id"]: str(error)[:200]}) from None
        per_meter_scales[meter["meter_id"]] = scales
        all_boundaries.extend(boundaries)

    stitched_values, stitched_present, scout_mask = _frame(extent)
    stitched_present[1:] = True
    for row in stitched:
        stitched_values[row["slot"]] = [row[field] for field in SIGNALS]
    stitched_scales = _scales(stitched_values, stitched_present, scout_mask)
    all_boundaries.extend(_pick_boundaries(
        STITCHED_SOURCE, stitched_values, stitched_present, scout_mask, width,
        stitched_scales, eligible=eligible,
    ))

    evidence = {}
    for boundary in all_boundaries:
        evidence.setdefault(_consensus_key(boundary), []).append(boundary)

    expected_sources = {meter["meter_id"] for meter in meters} | {STITCHED_SOURCE}
    consensus = []
    confirmed_total = 0
    for key, hits in evidence.items():
        sources = {hit["meter_id"] for hit in hits}
        if sources != expected_sources:
            continue
        stitched_hit = next(hit for hit in hits if hit["meter_id"] == STITCHED_SOURCE)
        confirmed_total += sum(1 for hit in hits if hit["confirmed"])
        consensus.append({
            "boundary_slot": key[0],
            "dominant_reading": key[1],
            "direction": key[2],
            "window_start_slot": stitched_hit["window_start_slot"],
            "window_end_slot": stitched_hit["window_end_slot"],
            "confirmation_strength": stitched_hit["confirmation_strength"],
            "confirming_sources": sorted(sources),
        })
    consensus.sort(key=lambda item: item["boundary_slot"])

    metrics = {
        "candidate_boundary_count": len({_consensus_key(b) for b in all_boundaries}),
        "consensus_boundary_count": len(consensus),
        "holdout_confirmed_share": (
            number(confirmed_total / len(all_boundaries)) if all_boundaries else 1.0
        ),
    }
    diagnostics = {
        "window_slots": width,
        "canonical_extent": extent,
        "candidate_threshold": DETECTION_THRESHOLD,
        "confirmation_threshold": CONFIRM_THRESHOLD,
        "reading_scales": dict(zip(SIGNALS, map(number, stitched_scales))),
        "per_meter_scales": {
            meter_id: dict(zip(SIGNALS, map(number, scales)))
            for meter_id, scales in per_meter_scales.items()
        },
        "consensus_boundaries": consensus,
    }

    return {
        "status": "stitched",
        "offsets": offsets,
        "stitched_rows": stitched,
        "provenance": provenance,
        "consensus": consensus,
        "boundaries": sorted(all_boundaries, key=lambda item: (item["boundary_slot"], item["meter_id"])),
        "metrics": metrics,
        "diagnostics": diagnostics,
    }


def _consensus_key(boundary):
    return boundary["boundary_slot"], boundary["dominant_reading"], boundary["direction"]


def overlaps(left_start, left_end, right_start, right_end):
    """True when two closed slot windows share at least one slot."""
    return left_start <= right_end and right_start <= left_end
