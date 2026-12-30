"""Pure domain model for platform service SLO ownership, recovery docs, and concurrency."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

GENESIS_HASH = "0" * 64
MAX_PATH_LENGTH = 256
_ROLE_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")


class OwnershipState(str, Enum):
    """Lifecycle states of a service SLO ownership and recovery record."""

    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    RECORDED = "RECORDED"
    REJECTED = "REJECTED"


ALLOWED_TRANSITIONS: dict[OwnershipState, frozenset[OwnershipState]] = {
    OwnershipState.DRAFT: frozenset({OwnershipState.VALIDATED, OwnershipState.REJECTED}),
    OwnershipState.VALIDATED: frozenset({OwnershipState.RECORDED, OwnershipState.REJECTED}),
    OwnershipState.RECORDED: frozenset(),
    OwnershipState.REJECTED: frozenset(),
}


class SloOwnershipError(Exception):
    """Base domain exception for service SLO ownership and recovery errors."""


class InvalidOwnershipTransitionError(SloOwnershipError):
    """Raised fail-closed on illegal ownership lifecycle transitions."""


class IdempotencyConflictError(SloOwnershipError):
    """Raised fail-closed when an idempotency key is reused with a different payload."""


class ConcurrencyConflictError(SloOwnershipError):
    """Raised fail-closed when an optimistic concurrency version check fails."""

    def __init__(
        self,
        *,
        objective_key: str,
        expected_version: int,
        actual_version: int,
    ) -> None:
        self.objective_key = objective_key
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Concurrency conflict for '{objective_key}': "
            f"expected version {expected_version}, actual version {actual_version}"
        )


class SloArchitectureGapError(SloOwnershipError):
    """Raised fail-closed when an SLO lacks ownership or recovery runbook evidence."""

    def __init__(self, report: SloGapReport) -> None:
        self.report = report
        codes = ", ".join(issue.code for issue in report.issues)
        super().__init__(
            f"SLO ownership gap for '{report.service_id}:{report.slo_name}': {codes}"
        )


def assert_valid_transition(
    from_state: OwnershipState, to_state: OwnershipState
) -> None:
    """Enforce allowed ownership state transitions fail-closed."""
    if to_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
        raise InvalidOwnershipTransitionError(
            f"Transition {from_state.value} -> {to_state.value} is not permitted"
        )


def is_safe_repo_relative_path(raw_path: str) -> bool:
    """Allow only normalized repo-relative paths without traversal, control chars, or host leaks."""
    if not raw_path or raw_path.strip() != raw_path:
        return False
    if len(raw_path) > MAX_PATH_LENGTH or "\\" in raw_path:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
        return False
    if raw_path.startswith("/") or raw_path.startswith("~") or _DRIVE_PATTERN.match(raw_path):
        return False
    parts = raw_path.split("/")
    if any(part in ("", ".", "..") or len(part) > 255 for part in parts):
        return False
    return True


def is_valid_owner_role(role: str) -> bool:
    """Enforce role-only anonymity (canonical squad or role identifiers only)."""
    return bool(_ROLE_PATTERN.fullmatch(role))


@dataclass(frozen=True)
class SloGapIssue:
    """Single structured architecture gap finding for an SLO (FP2)."""

    code: str
    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "message": self.message}


@dataclass(frozen=True)
class SloGapReport:
    """Structured report of missing SLO ownership or recovery documentation (FP2)."""

    card_id: str
    service_id: str
    slo_name: str
    slo_spec_ref: str
    owner_role: str
    recovery_runbook_ref: str
    issues: tuple[SloGapIssue, ...]

    @property
    def complete(self) -> bool:
        return len(self.issues) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "service_id": self.service_id,
            "slo_name": self.slo_name,
            "slo_spec_ref": self.slo_spec_ref,
            "owner_role": self.owner_role,
            "recovery_runbook_ref": self.recovery_runbook_ref,
            "complete": self.complete,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class SloOwnershipRequest:
    """Command to atomically record or update service SLO ownership with optimistic locking."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    service_id: str
    slo_name: str
    objective_target: float
    choreography_ref: str
    slo_spec_ref: str
    owner_role: str
    recovery_runbook_ref: str
    actor_role: str
    idempotency_key: str
    expected_version: int = 0

    @property
    def objective_key(self) -> str:
        return f"{self.service_id}:{self.slo_name}"

    def payload_digest(self) -> str:
        canonical = json.dumps(
            {
                "card_id": self.card_id,
                "use_case_id": self.use_case_id,
                "feature_set_id": self.feature_set_id,
                "feature_id": self.feature_id,
                "service_id": self.service_id,
                "slo_name": self.slo_name,
                "objective_target": self.objective_target,
                "choreography_ref": self.choreography_ref,
                "slo_spec_ref": self.slo_spec_ref,
                "owner_role": self.owner_role,
                "recovery_runbook_ref": self.recovery_runbook_ref,
                "actor_role": self.actor_role,
                "expected_version": self.expected_version,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SloOwnershipRecord:
    """Versioned committed ownership & recovery record for a service SLO."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    service_id: str
    slo_name: str
    objective_target: float
    choreography_ref: str
    slo_spec_ref: str
    owner_role: str
    recovery_runbook_ref: str
    version: int
    state: OwnershipState
    recorded_at_utc: str

    @property
    def objective_key(self) -> str:
        return f"{self.service_id}:{self.slo_name}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "use_case_id": self.use_case_id,
            "feature_set_id": self.feature_set_id,
            "feature_id": self.feature_id,
            "service_id": self.service_id,
            "slo_name": self.slo_name,
            "objective_target": self.objective_target,
            "choreography_ref": self.choreography_ref,
            "slo_spec_ref": self.slo_spec_ref,
            "owner_role": self.owner_role,
            "recovery_runbook_ref": self.recovery_runbook_ref,
            "version": self.version,
            "state": self.state.value,
            "recorded_at_utc": self.recorded_at_utc,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SloOwnershipRecord:
        return cls(
            card_id=data["card_id"],
            use_case_id=data["use_case_id"],
            feature_set_id=data["feature_set_id"],
            feature_id=data["feature_id"],
            service_id=data["service_id"],
            slo_name=data["slo_name"],
            objective_target=float(data["objective_target"]),
            choreography_ref=data["choreography_ref"],
            slo_spec_ref=data["slo_spec_ref"],
            owner_role=data["owner_role"],
            recovery_runbook_ref=data["recovery_runbook_ref"],
            version=int(data["version"]),
            state=OwnershipState(data["state"]),
            recorded_at_utc=data["recorded_at_utc"],
        )


@dataclass(frozen=True)
class SloOwnershipAuditEntry:
    """Tamper-evident SHA-256 hash-chained audit entry for SLO ownership updates."""

    sequence: int
    previous_hash: str
    timestamp_utc: str
    card_id: str
    service_id: str
    slo_name: str
    version: int
    from_state: OwnershipState
    to_state: OwnershipState
    choreography_ref: str
    slo_spec_ref: str
    owner_role: str
    recovery_runbook_ref: str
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
        service_id: str,
        slo_name: str,
        version: int,
        from_state: OwnershipState,
        to_state: OwnershipState,
        choreography_ref: str,
        slo_spec_ref: str,
        owner_role: str,
        recovery_runbook_ref: str,
        actor_role: str,
        idempotency_key: str,
    ) -> str:
        payload = json.dumps(
            {
                "sequence": sequence,
                "previous_hash": previous_hash,
                "timestamp_utc": timestamp_utc,
                "card_id": card_id,
                "service_id": service_id,
                "slo_name": slo_name,
                "version": version,
                "from_state": from_state.value,
                "to_state": to_state.value,
                "choreography_ref": choreography_ref,
                "slo_spec_ref": slo_spec_ref,
                "owner_role": owner_role,
                "recovery_runbook_ref": recovery_runbook_ref,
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
            service_id=self.service_id,
            slo_name=self.slo_name,
            version=self.version,
            from_state=self.from_state,
            to_state=self.to_state,
            choreography_ref=self.choreography_ref,
            slo_spec_ref=self.slo_spec_ref,
            owner_role=self.owner_role,
            recovery_runbook_ref=self.recovery_runbook_ref,
            actor_role=self.actor_role,
            idempotency_key=self.idempotency_key,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "previous_hash": self.previous_hash,
            "timestamp_utc": self.timestamp_utc,
            "card_id": self.card_id,
            "service_id": self.service_id,
            "slo_name": self.slo_name,
            "version": self.version,
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "choreography_ref": self.choreography_ref,
            "slo_spec_ref": self.slo_spec_ref,
            "owner_role": self.owner_role,
            "recovery_runbook_ref": self.recovery_runbook_ref,
            "actor_role": self.actor_role,
            "idempotency_key": self.idempotency_key,
            "entry_hash": self.entry_hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SloOwnershipAuditEntry:
        return cls(
            sequence=int(data["sequence"]),
            previous_hash=data["previous_hash"],
            timestamp_utc=data["timestamp_utc"],
            card_id=data["card_id"],
            service_id=data["service_id"],
            slo_name=data["slo_name"],
            version=int(data["version"]),
            from_state=OwnershipState(data["from_state"]),
            to_state=OwnershipState(data["to_state"]),
            choreography_ref=data["choreography_ref"],
            slo_spec_ref=data["slo_spec_ref"],
            owner_role=data["owner_role"],
            recovery_runbook_ref=data["recovery_runbook_ref"],
            actor_role=data["actor_role"],
            idempotency_key=data["idempotency_key"],
            entry_hash=data["entry_hash"],
        )


@dataclass(frozen=True)
class SloOwnershipOutcome:
    """Exit DTO returned after atomic CAS commit or idempotent replay."""

    record: SloOwnershipRecord
    audit_entry: SloOwnershipAuditEntry
    replayed: bool = False


@dataclass(frozen=True)
class AuditChainVerification:
    """Integrity verification result for the SLO ownership audit chain."""

    valid: bool
    entry_count: int
    head_hash: str
    errors: tuple[str, ...]


@dataclass(frozen=True)
class SloOwnershipAuditSummary:
    """Summary produced by a repository-wide concurrent SLO ownership audit."""

    choreography_ref: str
    recorded_count: int
    replayed_count: int
    gap_reports: tuple[SloGapReport, ...]
    chain_verification: AuditChainVerification

    @property
    def complete(self) -> bool:
        return (
            len(self.gap_reports) == 0
            and (self.recorded_count + self.replayed_count) > 0
            and self.chain_verification.valid
        )
