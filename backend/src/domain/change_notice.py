"""Pure state machine for change-point handoff notices.

A notice tracks one consensus change point through its life. The transitions
encode the operational rules around meter replacement and shift handover:

* a point only goes out (``issued``) once every meter set and the stitched log
  detect the same slot, dominant channel and direction;
* a batch that cannot be stitched stays ``held`` and nothing new is sent;
* an invalid notice that nobody signed is revoked outright;
* an invalid notice already signed moves to ``withdrawing`` and waits for the
  successor to confirm; while withdrawal is pending, only new points whose
  window overlaps that old window are ``withheld``;
* signing and time-sync corrections can race; the database serialises them
  with row locks and ``confirmed_at`` decides who was first.
"""
from src.domain.meters import overlaps


# States that never move again during an ordinary recompute.
LOCKED_STATES = ("revoked", "withdrawing", "withheld")
# States that represent a live, hand-off-eligible claim on a consensus key.
LIVE_STATES = ("held", "issued", "signed", "withheld", "withdrawing")


def key_of(notice):
    return notice["boundary_slot"], notice["dominant_reading"], notice["direction"]


def _overlaps_any_withdrawing(notices, window):
    return any(
        notice["state"] == "withdrawing"
        and overlaps(
            notice["window_start_slot"], notice["window_end_slot"],
            window["window_start_slot"], window["window_end_slot"],
        )
        for notice in notices
    )


def _release_unblocked(notices, occupied_windows):
    """Release withheld notices once no occupied (withdrawing) window overlaps."""
    released = {}
    for notice in notices:
        if notice["state"] != "withheld":
            continue
        blocked = any(
            overlaps(
                holder["window_start_slot"], holder["window_end_slot"],
                notice["window_start_slot"], notice["window_end_slot"],
            )
            for holder in occupied_windows
        )
        if not blocked:
            released[notice["id"]] = "issued"
    return released


def reconcile_on_recompute(existing, consensus_points):
    """Reconcile stored notices against a fresh, successful recompute.

    Returns ``transitions`` (notice id -> new state) and ``create`` (specs for
    brand-new notices). Already-locked notices are never touched here.
    """
    transitions = {}
    consensus_by_key = {
        (point["boundary_slot"], point["dominant_reading"], point["direction"]): point
        for point in consensus_points
    }
    live_keys = {
        key_of(notice)
        for notice in existing
        if notice["state"] in LIVE_STATES and notice["state"] != "revoked"
    }

    for notice in existing:
        state = notice["state"]
        if state in LOCKED_STATES:
            continue
        still_detected = key_of(notice) in consensus_by_key
        if not still_detected:
            if state == "signed":
                transitions[notice["id"]] = "withdrawing"
            else:  # held or unsigned issued: invalid and not yet signed.
                transitions[notice["id"]] = "revoked"
            continue
        if state == "held":
            window = consensus_by_key[key_of(notice)]
            transitions[notice["id"]] = (
                "withheld" if _overlaps_any_withdrawing(existing, window) else "issued"
            )
        # issued and signed stay as they are while the claim still holds.

    create = []
    for point in consensus_points:
        key = (point["boundary_slot"], point["dominant_reading"], point["direction"])
        if key in live_keys:
            continue
        create.append({
            **point,
            "state": "withheld" if _overlaps_any_withdrawing(existing, point) else "issued",
        })
    return {"transitions": transitions, "create": create}


def reconcile_on_suspend(existing):
    """A failed stitch sends nothing new; live notices simply keep their state."""
    return {"transitions": {}, "create": []}


def request_withdrawal(notice):
    if notice["state"] != "signed":
        raise ValueError("Only a signed notice can be withdrawn.")
    return "withdrawing"


def sign(notice):
    if notice["state"] != "issued":
        raise ValueError("Only an issued, unsigned notice can be signed.")
    return "signed"


def confirm_withdrawal(existing, target_id):
    """Successor confirms a withdrawal; release points no longer blocked."""
    target = next((notice for notice in existing if notice["id"] == target_id), None)
    if target is None:
        raise ValueError("Notice was not found.")
    if target["state"] != "withdrawing":
        raise ValueError("Only a notice awaiting withdrawal confirmation can be confirmed.")
    transitions = {target_id: "revoked"}
    after = [
        {**notice, "state": transitions.get(notice["id"], notice["state"])}
        for notice in existing
    ]
    remaining = [notice for notice in after if notice["state"] == "withdrawing"]
    transitions.update(_release_unblocked(after, remaining))
    return transitions


def reject_withdrawal(existing, target_id):
    """Successor declines the withdrawal; the signed notice stands again.

    The restored signed window still occupies the slot range, so overlapping
    withheld notices remain blocked and the window counts as occupied.
    """
    target = next((notice for notice in existing if notice["id"] == target_id), None)
    if target is None:
        raise ValueError("Notice was not found.")
    if target["state"] != "withdrawing":
        raise ValueError("Only a notice awaiting withdrawal confirmation can be rejected.")
    transitions = {target_id: "signed"}
    after = [
        {**notice, "state": transitions.get(notice["id"], notice["state"])}
        for notice in existing
    ]
    occupied = [
        notice for notice in after
        if notice["state"] == "withdrawing" or notice["id"] == target_id
    ]
    transitions.update(_release_unblocked(after, occupied))
    return transitions
