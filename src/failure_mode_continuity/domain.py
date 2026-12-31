"""Pure domain model for failure mode and business continuity review idempotency."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

GENESIS_HASH = "0" * 64
AUDIT_EXPORT_SCHEMA_VERSION = "1.0"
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


class ConcurrencyConflictError(ContinuityReviewError):
    """Raised fail-closed when an optimistic concurrency version check fails."""

    def __init__(
        self,
        *,
        failure_mode_id: str,
        expected_version: int,
        actual_version: int,
    ) -> None:
        self.failure_mode_id = failure_mode_id
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Concurrency conflict for failure mode '{failure_mode_id}': "
            f"expected version {expected_version}, actual version {actual_version}"
        )


class ArchitectureGapError(ContinuityReviewError):
    """Raised fail-closed when a failure mode lacks detection or recovery evidence."""

    def __init__(self, report: ArchitectureGapReport) -> None:
        self.report = report
        codes = ", ".join(issue.code for issue in report.issues)
        super().__init__(
            f"Architecture gap for failure mode '{report.failure_mode_id}': {codes}"
        )


class AuditTrailError(ContinuityReviewError):
    """Raised fail-closed on invalid audit trail queries or operations."""


class AuditTrailIntegrityError(AuditTrailError):
    """Raised fail-closed when audit trail or export integrity verification fails."""

    def __init__(self, verification: AuditChainVerification) -> None:
        self.verification = verification
        detail = "; ".join(verification.errors) or "audit trail integrity violation"
        super().__init__(f"Audit trail integrity check failed: {detail}")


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
    expected_version: int | None = None

    def payload_digest(self) -> str:
        body: dict[str, Any] = {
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
        }
        if self.expected_version is not None:
            body["expected_version"] = self.expected_version
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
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
    version: int = 1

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
            "version": self.version,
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
            version=int(data.get("version", 1)),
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


@dataclass(frozen=True)
class AuditTrailQuery:
    """Filter and pagination bounds for querying the continuity audit trail."""

    card_id: str | None = None
    failure_mode_id: str | None = None
    actor_role: str | None = None
    from_sequence: int | None = None
    to_sequence: int | None = None
    limit: int | None = None

    def validate(self, *, strict_anonymity: bool = True) -> None:
        if self.from_sequence is not None and self.from_sequence < 1:
            raise AuditTrailError("from_sequence must be >= 1")
        if self.to_sequence is not None and self.to_sequence < 1:
            raise AuditTrailError("to_sequence must be >= 1")
        if (
            self.from_sequence is not None
            and self.to_sequence is not None
            and self.to_sequence < self.from_sequence
        ):
            raise AuditTrailError("to_sequence must be >= from_sequence")
        if self.limit is not None and self.limit <= 0:
            raise AuditTrailError("limit must be positive")
        if (
            strict_anonymity
            and self.actor_role is not None
            and not is_valid_actor_role(self.actor_role)
        ):
            raise AuditTrailError(
                "actor_role filter must be a canonical role identifier without personal identity"
            )


@dataclass(frozen=True)
class AuditTrailSnapshot:
    """Immutable query snapshot of the continuity audit trail with deterministic digest."""

    entries: tuple[ContinuityAuditEntry, ...]
    total_entries: int
    head_hash: str
    chain_valid: bool
    snapshot_digest: str

    @staticmethod
    def compute_digest(
        *,
        entries: tuple[ContinuityAuditEntry, ...],
        total_entries: int,
        head_hash: str,
        chain_valid: bool,
    ) -> str:
        payload = json.dumps(
            {
                "entries": [entry.to_dict() for entry in entries],
                "total_entries": total_entries,
                "head_hash": head_hash,
                "chain_valid": chain_valid,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": [entry.to_dict() for entry in self.entries],
            "total_entries": self.total_entries,
            "head_hash": self.head_hash,
            "chain_valid": self.chain_valid,
            "snapshot_digest": self.snapshot_digest,
        }


@dataclass(frozen=True)
class AuditTrailExport:
    """Tamper-evident export bundle of the continuity audit trail."""

    schema_version: str
    exported_at_utc: str
    card_id: str
    choreography_ref: str
    entry_count: int
    head_hash: str
    entries: tuple[ContinuityAuditEntry, ...]
    export_digest: str

    @staticmethod
    def compute_digest(
        *,
        schema_version: str,
        exported_at_utc: str,
        card_id: str,
        choreography_ref: str,
        entry_count: int,
        head_hash: str,
        entries: tuple[ContinuityAuditEntry, ...],
    ) -> str:
        payload = json.dumps(
            {
                "schema_version": schema_version,
                "exported_at_utc": exported_at_utc,
                "card_id": card_id,
                "choreography_ref": choreography_ref,
                "entry_count": entry_count,
                "head_hash": head_hash,
                "entries": [entry.to_dict() for entry in entries],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "exported_at_utc": self.exported_at_utc,
            "card_id": self.card_id,
            "choreography_ref": self.choreography_ref,
            "entry_count": self.entry_count,
            "head_hash": self.head_hash,
            "entries": [entry.to_dict() for entry in self.entries],
            "export_digest": self.export_digest,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AuditTrailExport:
        raw_entries = data["entries"]
        if not isinstance(raw_entries, list):
            raise ValueError("entries must be a list")
        entries = tuple(ContinuityAuditEntry.from_dict(item) for item in raw_entries)
        return cls(
            schema_version=str(data["schema_version"]),
            exported_at_utc=str(data["exported_at_utc"]),
            card_id=str(data["card_id"]),
            choreography_ref=str(data["choreography_ref"]),
            entry_count=int(data["entry_count"]),
            head_hash=str(data["head_hash"]),
            entries=entries,
            export_digest=str(data["export_digest"]),
        )


def verify_audit_entries(
    entries: list[ContinuityAuditEntry] | tuple[ContinuityAuditEntry, ...],
    *,
    strict_anonymity: bool = False,
) -> AuditChainVerification:
    """Verify sequence monotonicity, hash-chain linkage, SHA-256 digests, and optional anonymity."""
    errors: list[str] = []
    expected_prev = GENESIS_HASH
    for expected_seq, entry in enumerate(entries, start=1):
        if entry.sequence != expected_seq:
            errors.append(f"sequence gap at index {expected_seq}: found {entry.sequence}")
        if entry.previous_hash != expected_prev:
            errors.append(
                f"broken previous_hash at sequence {entry.sequence}: "
                f"expected {expected_prev}, found {entry.previous_hash}"
            )
        recomputed = entry.expected_hash()
        if entry.entry_hash != recomputed:
            errors.append(
                f"tampered entry_hash at sequence {entry.sequence}: "
                f"expected {recomputed}, found {entry.entry_hash}"
            )
        if strict_anonymity and not is_valid_actor_role(entry.actor_role):
            errors.append(
                f"anonymity violation at sequence {entry.sequence}: "
                f"invalid actor_role '{entry.actor_role}'"
            )
        expected_prev = entry.entry_hash
    return AuditChainVerification(
        valid=len(errors) == 0,
        entry_count=len(entries),
        head_hash=expected_prev,
        errors=tuple(errors),
    )


def verify_audit_trail_export(
    payload: dict[str, Any],
    *,
    strict_anonymity: bool = True,
) -> AuditChainVerification:
    """Verify a serialized AuditTrailExport bundle fail-closed."""
    try:
        export = AuditTrailExport.from_dict(payload)
    except (KeyError, TypeError, ValueError) as exc:
        return AuditChainVerification(
            valid=False,
            entry_count=0,
            head_hash=GENESIS_HASH,
            errors=(f"malformed audit trail export: {exc}",),
        )

    errors: list[str] = []
    if export.schema_version != AUDIT_EXPORT_SCHEMA_VERSION:
        errors.append(
            f"unsupported schema_version '{export.schema_version}' "
            f"(expected '{AUDIT_EXPORT_SCHEMA_VERSION}')"
        )
    if export.entry_count != len(export.entries):
        errors.append(
            f"entry_count mismatch: declared {export.entry_count}, found {len(export.entries)}"
        )

    chain_result = verify_audit_entries(export.entries, strict_anonymity=strict_anonymity)
    errors.extend(chain_result.errors)

    if export.head_hash != chain_result.head_hash:
        errors.append(
            f"head_hash mismatch: declared {export.head_hash}, computed {chain_result.head_hash}"
        )

    expected_digest = AuditTrailExport.compute_digest(
        schema_version=export.schema_version,
        exported_at_utc=export.exported_at_utc,
        card_id=export.card_id,
        choreography_ref=export.choreography_ref,
        entry_count=export.entry_count,
        head_hash=export.head_hash,
        entries=export.entries,
    )
    if export.export_digest != expected_digest:
        errors.append(
            f"export_digest mismatch: declared {export.export_digest}, computed {expected_digest}"
        )

    return AuditChainVerification(
        valid=len(errors) == 0,
        entry_count=len(export.entries),
        head_hash=chain_result.head_hash,
        errors=tuple(errors),
    )
