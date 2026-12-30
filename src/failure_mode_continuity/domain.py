"""Pure domain model for failure mode and business continuity review idempotency."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

GENESIS_HASH = "0" * 64
_ROLE_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")


class ReviewState(str, Enum):
    """Lifecycle states of a failure-mode continuity review."""

    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    RECORDED = "RECORDED"
    REJECTED = "REJECTED"


ALLOWED_TRANSITIONS: dict[ReviewState, frozenset[ReviewState]] = {
    ReviewState.DRAFT: frozenset({ReviewState.VALIDATED, ReviewState.REJECTED}),
    ReviewState.VALIDATED: frozenset({ReviewState.RECORDED, ReviewState.REJECTED}),
    ReviewState.RECORDED: frozenset(),
    ReviewState.REJECTED: frozenset(),
}


class ContinuityReviewError(Exception):
    """Base domain exception for failure-mode continuity review errors."""


class InvalidReviewTransitionError(ContinuityReviewError):
    """Raised when an illegal review state transition is attempted."""


class IdempotencyConflictError(ContinuityReviewError):
    """Raised fail-closed when an idempotency key is reused with a different payload."""


class ArchitectureGapError(ContinuityReviewError):
    """Raised fail-closed when a failure mode lacks detection or recovery evidence."""

    def __init__(self, report: ArchitectureGapReport) -> None:
        self.report = report
        codes = ", ".join(issue.code for issue in report.issues)
        super().__init__(
            f"Architecture gap for failure mode '{report.failure_mode_id}': {codes}"
        )


def assert_valid_transition(from_state: ReviewState, to_state: ReviewState) -> None:
    """Enforce allowed review state transitions."""
    if to_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
        raise InvalidReviewTransitionError(
            f"Transition {from_state.value} -> {to_state.value} is not permitted"
        )


def is_safe_repo_relative_path(raw_path: str) -> bool:
    """Allow only normalized repo-relative paths with no traversal or host path leakage."""
    if not raw_path or raw_path.strip() != raw_path:
        return False
    if "\x00" in raw_path or "\\" in raw_path:
        return False
    if raw_path.startswith("/") or raw_path.startswith("~") or _DRIVE_PATTERN.match(raw_path):
        return False
    parts = raw_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    return True


def is_valid_actor_role(actor_role: str) -> bool:
    """Enforce role-only anonymity (reject personal handles, emails, and paths)."""
    return bool(_ROLE_PATTERN.fullmatch(actor_role))


@dataclass(frozen=True)
class ArchitectureGapIssue:
    """Single structured architecture gap finding (FP2)."""

    code: str
    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "message": self.message}


@dataclass(frozen=True)
class ArchitectureGapReport:
    """Structured report of missing detection or recovery evidence (FP2)."""

    card_id: str
    failure_mode_id: str
    detection_ref: str
    recovery_ref: str
    issues: tuple[ArchitectureGapIssue, ...]

    @property
    def complete(self) -> bool:
        return len(self.issues) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "failure_mode_id": self.failure_mode_id,
            "detection_ref": self.detection_ref,
            "recovery_ref": self.recovery_ref,
            "complete": self.complete,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class FailureModeReviewRequest:
    """Command to idempotently validate and record a failure-mode continuity review."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    failure_mode_id: str
    choreography_ref: str
    detection_ref: str
    detection_signal: str
    recovery_ref: str
    rto_seconds: int
    actor_role: str
    idempotency_key: str

    def payload_digest(self) -> str:
        canonical = json.dumps(
            {
                "card_id": self.card_id,
                "use_case_id": self.use_case_id,
                "feature_set_id": self.feature_set_id,
                "feature_id": self.feature_id,
                "failure_mode_id": self.failure_mode_id,
                "choreography_ref": self.choreography_ref,
                "detection_ref": self.detection_ref,
                "detection_signal": self.detection_signal,
                "recovery_ref": self.recovery_ref,
                "rto_seconds": self.rto_seconds,
                "actor_role": self.actor_role,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class FailureModeReviewRecord:
    """Committed failure-mode continuity review linking detection and recovery evidence."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    failure_mode_id: str
    choreography_ref: str
    detection_ref: str
    detection_signal: str
    recovery_ref: str
    rto_seconds: int
    state: ReviewState
    recorded_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "use_case_id": self.use_case_id,
            "feature_set_id": self.feature_set_id,
            "feature_id": self.feature_id,
            "failure_mode_id": self.failure_mode_id,
            "choreography_ref": self.choreography_ref,
            "detection_ref": self.detection_ref,
            "detection_signal": self.detection_signal,
            "recovery_ref": self.recovery_ref,
            "rto_seconds": self.rto_seconds,
            "state": self.state.value,
            "recorded_at_utc": self.recorded_at_utc,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FailureModeReviewRecord:
        return cls(
            card_id=data["card_id"],
            use_case_id=data["use_case_id"],
            feature_set_id=data["feature_set_id"],
            feature_id=data["feature_id"],
            failure_mode_id=data["failure_mode_id"],
            choreography_ref=data["choreography_ref"],
            detection_ref=data["detection_ref"],
            detection_signal=data["detection_signal"],
            recovery_ref=data["recovery_ref"],
            rto_seconds=int(data["rto_seconds"]),
            state=ReviewState(data["state"]),
            recorded_at_utc=data["recorded_at_utc"],
        )


@dataclass(frozen=True)
class ContinuityAuditEntry:
    """Tamper-evident SHA-256 hash-chained audit entry for continuity reviews."""

    sequence: int
    previous_hash: str
    timestamp_utc: str
    card_id: str
    failure_mode_id: str
    from_state: ReviewState
    to_state: ReviewState
    choreography_ref: str
    detection_ref: str
    detection_signal: str
    recovery_ref: str
    actor_role: str
    idempotency_key: str
    entry_hash: str

    @staticmethod
    def compute_hash(
        *,
        sequence: int,
        previous_hash: str,
        timestamp_utc: str,
        card_id: str,
        failure_mode_id: str,
        from_state: ReviewState,
        to_state: ReviewState,
        choreography_ref: str,
        detection_ref: str,
        detection_signal: str,
        recovery_ref: str,
        actor_role: str,
        idempotency_key: str,
    ) -> str:
        payload = json.dumps(
            {
                "sequence": sequence,
                "previous_hash": previous_hash,
                "timestamp_utc": timestamp_utc,
                "card_id": card_id,
                "failure_mode_id": failure_mode_id,
                "from_state": from_state.value,
                "to_state": to_state.value,
                "choreography_ref": choreography_ref,
                "detection_ref": detection_ref,
                "detection_signal": detection_signal,
                "recovery_ref": recovery_ref,
                "actor_role": actor_role,
                "idempotency_key": idempotency_key,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def expected_hash(self) -> str:
        return self.compute_hash(
            sequence=self.sequence,
            previous_hash=self.previous_hash,
            timestamp_utc=self.timestamp_utc,
            card_id=self.card_id,
            failure_mode_id=self.failure_mode_id,
            from_state=self.from_state,
            to_state=self.to_state,
            choreography_ref=self.choreography_ref,
            detection_ref=self.detection_ref,
            detection_signal=self.detection_signal,
            recovery_ref=self.recovery_ref,
            actor_role=self.actor_role,
            idempotency_key=self.idempotency_key,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "previous_hash": self.previous_hash,
            "timestamp_utc": self.timestamp_utc,
            "card_id": self.card_id,
            "failure_mode_id": self.failure_mode_id,
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "choreography_ref": self.choreography_ref,
            "detection_ref": self.detection_ref,
            "detection_signal": self.detection_signal,
            "recovery_ref": self.recovery_ref,
            "actor_role": self.actor_role,
            "idempotency_key": self.idempotency_key,
            "entry_hash": self.entry_hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ContinuityAuditEntry:
        return cls(
            sequence=int(data["sequence"]),
            previous_hash=data["previous_hash"],
            timestamp_utc=data["timestamp_utc"],
            card_id=data["card_id"],
            failure_mode_id=data["failure_mode_id"],
            from_state=ReviewState(data["from_state"]),
            to_state=ReviewState(data["to_state"]),
            choreography_ref=data["choreography_ref"],
            detection_ref=data["detection_ref"],
            detection_signal=data["detection_signal"],
            recovery_ref=data["recovery_ref"],
            actor_role=data["actor_role"],
            idempotency_key=data["idempotency_key"],
            entry_hash=data["entry_hash"],
        )


@dataclass(frozen=True)
class IdempotentReviewOutcome:
    """Exit DTO returned after atomic recording or idempotent replay."""

    record: FailureModeReviewRecord
    audit_entry: ContinuityAuditEntry
    replayed: bool = False


@dataclass(frozen=True)
class AuditChainVerification:
    """Integrity verification result for the continuity audit chain."""

    valid: bool
    entry_count: int
    head_hash: str
    errors: tuple[str, ...]


@dataclass(frozen=True)
class ContinuityAuditSummary:
    """Repository-wide failure-mode continuity review summary."""

    choreography_ref: str
    recorded_count: int
    replayed_count: int
    gap_reports: tuple[ArchitectureGapReport, ...]
    chain_verification: AuditChainVerification

    @property
    def complete(self) -> bool:
        return (
            len(self.gap_reports) == 0
            and (self.recorded_count + self.replayed_count) > 0
            and self.chain_verification.valid
        )
