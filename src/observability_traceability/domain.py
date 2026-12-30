"""Pure domain model for observability requirements traceability idempotency."""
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


class TraceabilityState(str, Enum):
    """Lifecycle states of an observability requirements traceability record."""

    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    RECORDED = "RECORDED"
    REJECTED = "REJECTED"


ALLOWED_TRANSITIONS: dict[TraceabilityState, frozenset[TraceabilityState]] = {
    TraceabilityState.DRAFT: frozenset({TraceabilityState.VALIDATED, TraceabilityState.REJECTED}),
    TraceabilityState.VALIDATED: frozenset(
        {TraceabilityState.RECORDED, TraceabilityState.REJECTED}
    ),
    TraceabilityState.RECORDED: frozenset(),
    TraceabilityState.REJECTED: frozenset(),
}


class TraceabilityReviewError(Exception):
    """Base domain exception for observability requirements traceability errors."""


class InvalidTraceabilityTransitionError(TraceabilityReviewError):
    """Raised when an illegal traceability state transition is attempted."""


class IdempotencyConflictError(TraceabilityReviewError):
    """Raised fail-closed when an idempotency key is reused with a different payload."""


class TraceabilityGapError(TraceabilityReviewError):
    """Raised fail-closed when a requirement lacks telemetry or verification evidence."""

    def __init__(self, report: TraceabilityGapReport) -> None:
        self.report = report
        codes = ", ".join(issue.code for issue in report.issues)
        super().__init__(
            f"Traceability gap for requirement '{report.requirement_id}': {codes}"
        )


def assert_valid_transition(
    from_state: TraceabilityState, to_state: TraceabilityState
) -> None:
    """Enforce allowed traceability state transitions."""
    if to_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
        raise InvalidTraceabilityTransitionError(
            f"Transition {from_state.value} -> {to_state.value} is not permitted"
        )


def is_safe_repo_relative_path(raw_path: str) -> bool:
    """Allow only normalized repo-relative paths with no traversal or host path leakage."""
    if not raw_path or raw_path.strip() != raw_path:
        return False
    if "\x00" in raw_path or "\\" in raw_path:
        return False
    if (
        raw_path.startswith("/")
        or raw_path.startswith("~")
        or _DRIVE_PATTERN.match(raw_path)
    ):
        return False
    parts = raw_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    return True


def is_valid_actor_role(actor_role: str) -> bool:
    """Enforce role-only anonymity (reject personal handles, emails, and paths)."""
    return bool(_ROLE_PATTERN.fullmatch(actor_role))


@dataclass(frozen=True)
class TraceabilityGapIssue:
    """Single structured observability traceability gap finding (FP2)."""

    code: str
    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "message": self.message}


@dataclass(frozen=True)
class TraceabilityGapReport:
    """Structured report of missing requirement, telemetry, or verification links (FP2)."""

    card_id: str
    requirement_id: str
    requirement_ref: str
    telemetry_ref: str
    verification_ref: str
    issues: tuple[TraceabilityGapIssue, ...]

    @property
    def complete(self) -> bool:
        return len(self.issues) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "requirement_id": self.requirement_id,
            "requirement_ref": self.requirement_ref,
            "telemetry_ref": self.telemetry_ref,
            "verification_ref": self.verification_ref,
            "complete": self.complete,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class TraceabilityReviewRequest:
    """Command to idempotently validate and record an observability traceability link."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    requirement_id: str
    choreography_ref: str
    requirement_ref: str
    telemetry_ref: str
    telemetry_signal: str
    verification_ref: str
    actor_role: str
    idempotency_key: str

    def payload_digest(self) -> str:
        canonical = json.dumps(
            {
                "card_id": self.card_id,
                "use_case_id": self.use_case_id,
                "feature_set_id": self.feature_set_id,
                "feature_id": self.feature_id,
                "requirement_id": self.requirement_id,
                "choreography_ref": self.choreography_ref,
                "requirement_ref": self.requirement_ref,
                "telemetry_ref": self.telemetry_ref,
                "telemetry_signal": self.telemetry_signal,
                "verification_ref": self.verification_ref,
                "actor_role": self.actor_role,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class TraceabilityReviewRecord:
    """Committed traceability record linking requirement, telemetry, and verification."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    requirement_id: str
    choreography_ref: str
    requirement_ref: str
    telemetry_ref: str
    telemetry_signal: str
    verification_ref: str
    state: TraceabilityState
    recorded_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "use_case_id": self.use_case_id,
            "feature_set_id": self.feature_set_id,
            "feature_id": self.feature_id,
            "requirement_id": self.requirement_id,
            "choreography_ref": self.choreography_ref,
            "requirement_ref": self.requirement_ref,
            "telemetry_ref": self.telemetry_ref,
            "telemetry_signal": self.telemetry_signal,
            "verification_ref": self.verification_ref,
            "state": self.state.value,
            "recorded_at_utc": self.recorded_at_utc,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TraceabilityReviewRecord:
        return cls(
            card_id=data["card_id"],
            use_case_id=data["use_case_id"],
            feature_set_id=data["feature_set_id"],
            feature_id=data["feature_id"],
            requirement_id=data["requirement_id"],
            choreography_ref=data["choreography_ref"],
            requirement_ref=data["requirement_ref"],
            telemetry_ref=data["telemetry_ref"],
            telemetry_signal=data["telemetry_signal"],
            verification_ref=data["verification_ref"],
            state=TraceabilityState(data["state"]),
            recorded_at_utc=data["recorded_at_utc"],
        )


@dataclass(frozen=True)
class TraceabilityAuditEntry:
    """Tamper-evident SHA-256 hash-chained audit entry for traceability links."""

    sequence: int
    previous_hash: str
    timestamp_utc: str
    card_id: str
    requirement_id: str
    from_state: TraceabilityState
    to_state: TraceabilityState
    choreography_ref: str
    requirement_ref: str
    telemetry_ref: str
    telemetry_signal: str
    verification_ref: str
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
        requirement_id: str,
        from_state: TraceabilityState,
        to_state: TraceabilityState,
        choreography_ref: str,
        requirement_ref: str,
        telemetry_ref: str,
        telemetry_signal: str,
        verification_ref: str,
        actor_role: str,
        idempotency_key: str,
    ) -> str:
        payload = json.dumps(
            {
                "sequence": sequence,
                "previous_hash": previous_hash,
                "timestamp_utc": timestamp_utc,
                "card_id": card_id,
                "requirement_id": requirement_id,
                "from_state": from_state.value,
                "to_state": to_state.value,
                "choreography_ref": choreography_ref,
                "requirement_ref": requirement_ref,
                "telemetry_ref": telemetry_ref,
                "telemetry_signal": telemetry_signal,
                "verification_ref": verification_ref,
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
            requirement_id=self.requirement_id,
            from_state=self.from_state,
            to_state=self.to_state,
            choreography_ref=self.choreography_ref,
            requirement_ref=self.requirement_ref,
            telemetry_ref=self.telemetry_ref,
            telemetry_signal=self.telemetry_signal,
            verification_ref=self.verification_ref,
            actor_role=self.actor_role,
            idempotency_key=self.idempotency_key,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "previous_hash": self.previous_hash,
            "timestamp_utc": self.timestamp_utc,
            "card_id": self.card_id,
            "requirement_id": self.requirement_id,
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "choreography_ref": self.choreography_ref,
            "requirement_ref": self.requirement_ref,
            "telemetry_ref": self.telemetry_ref,
            "telemetry_signal": self.telemetry_signal,
            "verification_ref": self.verification_ref,
            "actor_role": self.actor_role,
            "idempotency_key": self.idempotency_key,
            "entry_hash": self.entry_hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TraceabilityAuditEntry:
        return cls(
            sequence=int(data["sequence"]),
            previous_hash=data["previous_hash"],
            timestamp_utc=data["timestamp_utc"],
            card_id=data["card_id"],
            requirement_id=data["requirement_id"],
            from_state=TraceabilityState(data["from_state"]),
            to_state=TraceabilityState(data["to_state"]),
            choreography_ref=data["choreography_ref"],
            requirement_ref=data["requirement_ref"],
            telemetry_ref=data["telemetry_ref"],
            telemetry_signal=data["telemetry_signal"],
            verification_ref=data["verification_ref"],
            actor_role=data["actor_role"],
            idempotency_key=data["idempotency_key"],
            entry_hash=data["entry_hash"],
        )


@dataclass(frozen=True)
class IdempotentTraceabilityOutcome:
    """Exit DTO returned after atomic recording or idempotent replay."""

    record: TraceabilityReviewRecord
    audit_entry: TraceabilityAuditEntry
    replayed: bool = False


@dataclass(frozen=True)
class AuditChainVerification:
    """Integrity verification result for the traceability audit chain."""

    valid: bool
    entry_count: int
    head_hash: str
    errors: tuple[str, ...]


@dataclass(frozen=True)
class TraceabilityAuditSummary:
    """Repository-wide observability requirements traceability summary."""

    choreography_ref: str
    recorded_count: int
    replayed_count: int
    gap_reports: tuple[TraceabilityGapReport, ...]
    chain_verification: AuditChainVerification

    @property
    def complete(self) -> bool:
        return (
            len(self.gap_reports) == 0
            and (self.recorded_count + self.replayed_count) > 0
            and self.chain_verification.valid
        )
