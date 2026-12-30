"""Pure domain model for service SLO ownership and recovery documentation input validation."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

GENESIS_HASH = "0" * 64
_SERVICE_ID_PATTERN = re.compile(r"^svc-[a-z0-9]+(?:-[a-z0-9]+)+$")
_NAMESPACE_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,62}$")
_ROLE_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_SLO_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,63}$")
_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")


class OwnershipReviewState(str, Enum):
    """Lifecycle states of a service SLO ownership validation review."""

    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    RECORDED = "RECORDED"
    REJECTED = "REJECTED"


ALLOWED_TRANSITIONS: dict[OwnershipReviewState, frozenset[OwnershipReviewState]] = {
    OwnershipReviewState.DRAFT: frozenset(
        {OwnershipReviewState.VALIDATED, OwnershipReviewState.REJECTED}
    ),
    OwnershipReviewState.VALIDATED: frozenset(
        {OwnershipReviewState.RECORDED, OwnershipReviewState.REJECTED}
    ),
    OwnershipReviewState.RECORDED: frozenset(),
    OwnershipReviewState.REJECTED: frozenset(),
}


class SloOwnershipError(Exception):
    """Base domain exception for service SLO ownership validation errors."""


class InvalidOwnershipTransitionError(SloOwnershipError):
    """Raised when an illegal review state transition is attempted."""


class InputValidationError(SloOwnershipError):
    """Raised fail-closed when SLO ownership or recovery documentation input is invalid."""

    def __init__(self, report: ValidationReport) -> None:
        self.report = report
        codes = ", ".join(issue.code for issue in report.issues)
        super().__init__(
            f"Input validation failed for service '{report.service_id}' ({report.slo_name}): {codes}"
        )


def assert_valid_transition(
    from_state: OwnershipReviewState, to_state: OwnershipReviewState
) -> None:
    """Enforce allowed ownership review state transitions."""
    if to_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
        raise InvalidOwnershipTransitionError(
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


def is_valid_service_id(service_id: str) -> bool:
    """Validate canonical service identifier format (svc-<domain>-<name>)."""
    return bool(service_id) and len(service_id) <= 64 and bool(_SERVICE_ID_PATTERN.fullmatch(service_id))


def is_valid_namespace(namespace: str) -> bool:
    """Validate lowercase DNS-label Kubernetes namespace identifier."""
    return bool(_NAMESPACE_PATTERN.fullmatch(namespace))


def is_valid_owner_role(role: str) -> bool:
    """Enforce role-only anonymity (reject personal handles, emails, and paths)."""
    return bool(_ROLE_PATTERN.fullmatch(role))


def is_valid_slo_name(slo_name: str) -> bool:
    """Validate canonical SLO name identifier."""
    return bool(_SLO_NAME_PATTERN.fullmatch(slo_name))


def is_valid_objective_target(objective_pct: float) -> bool:
    """Validate SLO percentage objective strictly in (0, 100]."""
    if isinstance(objective_pct, bool) or not isinstance(objective_pct, (int, float)):
        return False
    val = float(objective_pct)
    return math.isfinite(val) and 0.0 < val <= 100.0


def is_valid_window_days(window_days: int) -> bool:
    """Validate SLO rolling window in days [1, 365]."""
    if isinstance(window_days, bool) or not isinstance(window_days, int):
        return False
    return 1 <= window_days <= 365


@dataclass(frozen=True)
class ValidationIssue:
    """Single structured input validation finding."""

    code: str
    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "message": self.message}


@dataclass(frozen=True)
class ValidationReport:
    """Structured input validation report for a service SLO ownership request."""

    card_id: str
    service_id: str
    slo_name: str
    slo_spec_ref: str
    recovery_runbook_ref: str
    issues: tuple[ValidationIssue, ...]

    @property
    def valid(self) -> bool:
        return len(self.issues) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "service_id": self.service_id,
            "slo_name": self.slo_name,
            "slo_spec_ref": self.slo_spec_ref,
            "recovery_runbook_ref": self.recovery_runbook_ref,
            "valid": self.valid,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class ServiceSloOwnershipRequest:
    """Command to validate and register a service SLO ownership and recovery mapping."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    service_id: str
    namespace: str
    owner_role: str
    slo_name: str
    objective_pct: float
    window_days: int
    choreography_ref: str
    slo_spec_ref: str
    recovery_runbook_ref: str
    actor_role: str


@dataclass(frozen=True)
class ServiceSloOwnershipRecord:
    """Committed service SLO ownership and recovery documentation record."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    service_id: str
    namespace: str
    owner_role: str
    slo_name: str
    objective_pct: float
    window_days: int
    choreography_ref: str
    slo_spec_ref: str
    recovery_runbook_ref: str
    state: OwnershipReviewState
    recorded_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "use_case_id": self.use_case_id,
            "feature_set_id": self.feature_set_id,
            "feature_id": self.feature_id,
            "service_id": self.service_id,
            "namespace": self.namespace,
            "owner_role": self.owner_role,
            "slo_name": self.slo_name,
            "objective_pct": self.objective_pct,
            "window_days": self.window_days,
            "choreography_ref": self.choreography_ref,
            "slo_spec_ref": self.slo_spec_ref,
            "recovery_runbook_ref": self.recovery_runbook_ref,
            "state": self.state.value,
            "recorded_at_utc": self.recorded_at_utc,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ServiceSloOwnershipRecord:
        return cls(
            card_id=data["card_id"],
            use_case_id=data["use_case_id"],
            feature_set_id=data["feature_set_id"],
            feature_id=data["feature_id"],
            service_id=data["service_id"],
            namespace=data["namespace"],
            owner_role=data["owner_role"],
            slo_name=data["slo_name"],
            objective_pct=float(data["objective_pct"]),
            window_days=int(data["window_days"]),
            choreography_ref=data["choreography_ref"],
            slo_spec_ref=data["slo_spec_ref"],
            recovery_runbook_ref=data["recovery_runbook_ref"],
            state=OwnershipReviewState(data["state"]),
            recorded_at_utc=data["recorded_at_utc"],
        )


@dataclass(frozen=True)
class OwnershipAuditEntry:
    """Tamper-evident SHA-256 hash-chained audit entry."""

    sequence: int
    previous_hash: str
    timestamp_utc: str
    card_id: str
    service_id: str
    owner_role: str
    slo_name: str
    from_state: OwnershipReviewState
    to_state: OwnershipReviewState
    slo_spec_ref: str
    recovery_runbook_ref: str
    actor_role: str
    entry_hash: str

    @staticmethod
    def compute_entry_hash(
        *,
        sequence: int,
        previous_hash: str,
        timestamp_utc: str,
        card_id: str,
        service_id: str,
        owner_role: str,
        slo_name: str,
        from_state: OwnershipReviewState,
        to_state: OwnershipReviewState,
        slo_spec_ref: str,
        recovery_runbook_ref: str,
        actor_role: str,
    ) -> str:
        payload = json.dumps(
            {
                "sequence": sequence,
                "previous_hash": previous_hash,
                "timestamp_utc": timestamp_utc,
                "card_id": card_id,
                "service_id": service_id,
                "owner_role": owner_role,
                "slo_name": slo_name,
                "from_state": from_state.value,
                "to_state": to_state.value,
                "slo_spec_ref": slo_spec_ref,
                "recovery_runbook_ref": recovery_runbook_ref,
                "actor_role": actor_role,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "previous_hash": self.previous_hash,
            "timestamp_utc": self.timestamp_utc,
            "card_id": self.card_id,
            "service_id": self.service_id,
            "owner_role": self.owner_role,
            "slo_name": self.slo_name,
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "slo_spec_ref": self.slo_spec_ref,
            "recovery_runbook_ref": self.recovery_runbook_ref,
            "actor_role": self.actor_role,
            "entry_hash": self.entry_hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OwnershipAuditEntry:
        return cls(
            sequence=int(data["sequence"]),
            previous_hash=data["previous_hash"],
            timestamp_utc=data["timestamp_utc"],
            card_id=data["card_id"],
            service_id=data["service_id"],
            owner_role=data["owner_role"],
            slo_name=data["slo_name"],
            from_state=OwnershipReviewState(data["from_state"]),
            to_state=OwnershipReviewState(data["to_state"]),
            slo_spec_ref=data["slo_spec_ref"],
            recovery_runbook_ref=data["recovery_runbook_ref"],
            actor_role=data["actor_role"],
            entry_hash=data["entry_hash"],
        )


@dataclass(frozen=True)
class OwnershipRegistrationOutcome:
    """Result returned by ServiceSloOwnershipService.register_slo_ownership."""

    record: ServiceSloOwnershipRecord
    audit_entry: OwnershipAuditEntry


@dataclass(frozen=True)
class AuditChainVerification:
    """Result of verifying the SHA-256 hash chain over all audit entries."""

    valid: bool
    entry_count: int
    head_hash: str
    errors: tuple[str, ...]


@dataclass(frozen=True)
class RepositoryValidationSummary:
    """Summary of validating all SLO specifications and recovery runbooks in the repository."""

    validated_count: int
    failed_reports: tuple[ValidationReport, ...]
    chain_verification: AuditChainVerification

    @property
    def complete(self) -> bool:
        return (
            self.validated_count > 0
            and len(self.failed_reports) == 0
            and self.chain_verification.valid
        )
