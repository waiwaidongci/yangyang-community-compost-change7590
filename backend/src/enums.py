from enum import StrEnum


class Role(StrEnum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    READER = "reader"


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Verdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class MeterSetState(StrEnum):
    STITCHED = "stitched"
    SUSPENDED = "suspended"


class NoticeState(StrEnum):
    HELD = "held"            # detected but the batch cannot be stitched yet
    ISSUED = "issued"        # sent for handoff, awaiting a signature
    SIGNED = "signed"        # signed off by the outgoing shift
    WITHDRAWING = "withdrawing"  # signed but invalidated; awaiting successor
    WITHHELD = "withheld"    # blocked by an overlapping withdrawing window
    REVOKED = "revoked"      # terminal: unsigned invalid or confirmed withdrawal


class NoticeEvent(StrEnum):
    CREATED = "created"
    ISSUED = "issued"
    HELD = "held"
    WITHHELD = "withheld"
    SIGNED = "signed"
    WITHDRAWAL_REQUESTED = "withdrawal_requested"
    WITHDRAWAL_CONFIRMED = "withdrawal_confirmed"
    WITHDRAWAL_REJECTED = "withdrawal_rejected"
    REVOKED = "revoked"


class SyncStatus(StrEnum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"
