"""Pure domain model for service SLO ownership and recovery documentation audit trail."""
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


class OwnershipAuditState(str, Enum):
    """Lifecycle states of a service SLO ownership audit transition."""

    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    RECORDED = "RECORDED"
    REJECTED = "REJECTED"


ALLOWED_TRANSITIONS: dict[OwnershipAuditState, frozenset[OwnershipAuditState]] = {
    OwnershipAuditState.DRAFT: frozenset(
        {OwnershipAuditState.VALIDATED, OwnershipAuditState.REJECTED}
    ),
    OwnershipAuditState.VALIDATED: frozenset(
        {OwnershipAuditState.RECORDED, OwnershipAuditState.REJECTED}
    ),
    OwnershipAuditState.RECORDED: frozenset(),
    OwnershipAuditState.REJECTED: frozenset(),
}


class SloOwnershipError(Exception):
    """Base domain exception for service SLO ownership audit errors."""


class InvalidAuditTransitionError(SloOwnershipError):
    """Raised when an illegal ownership audit state transition is attempted."""


class SloOwnershipValidationError(SloOwnershipError):
    """Raised fail-closed when an SLO lacks valid ownership or recovery documentation."""

    def __init__(self, report: SloValidationReport) -> None:
        self.report = report
        codes = ", ".join(issue.code for issue in report.issues)
        super().__init__(
            f"SLO ownership validation failed for '{report.service_id}/{report.objective_name}': {codes}"
        )


def assert_valid_transition(
    from_state: OwnershipAuditState, to_state: OwnershipAuditState
) -> None:
    """Enforce allowed ownership audit state transitions."""
    if to_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
        raise InvalidAuditTransitionError(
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


def is_valid_role(role: str) -> bool:
    """Enforce role-only anonymity (reject personal handles, emails, spaces, and paths)."""
    return bool(_ROLE_PATTERN.fullmatch(role))


@dataclass(frozen=True)
class SloValidationIssue:
    """Single structured SLO ownership or recovery documentation finding."""

    code: str
    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "message": self.message}


@dataclass(frozen=True)
class SloValidationReport:
    """Structured validation report for a service SLO ownership request."""

    card_id: str
    service_id: str
    objective_name: str
    slo_spec_ref: str
    recovery_doc_ref: str
    issues: tuple[SloValidationIssue, ...]

    @property
    def complete(self) -> bool:
        return len(self.issues) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "service_id": self.service_id,
            "objective_name": self.objective_name,
            "slo_spec_ref": self.slo_spec_ref,
            "recovery_doc_ref": self.recovery_doc_ref,
            "complete": self.complete,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class SloOwnershipRequest:
    """Command to validate and append a service SLO ownership & recovery record."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    service_id: str
    objective_name: str
    objective_target: float
    owner_role: str
    choreography_ref: str
    slo_spec_ref: str
    generated_rule_ref: str
    alert_name: str
    recovery_doc_ref: str
    actor_role: str
    change_reason: str


@dataclass(frozen=True)
class SloOwnershipRecord:
    """Committed service objective ownership and recovery documentation record."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    service_id: str
    objective_name: str
    objective_target: float
    owner_role: str
    choreography_ref: str
    slo_spec_ref: str
    generated_rule_ref: str
    alert_name: str
    recovery_doc_ref: str
    state: OwnershipAuditState
    recorded_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "use_case_id": self.use_case_id,
            "feature_set_id": self.feature_set_id,
            "feature_id": self.feature_id,
            "service_id": self.service_id,
            "objective_name": self.objective_name,
            "objective_target": self.objective_target,
            "owner_role": self.owner_role,
            "choreography_ref": self.choreography_ref,
            "slo_spec_ref": self.slo_spec_ref,
            "generated_rule_ref": self.generated_rule_ref,
            "alert_name": self.alert_name,
            "recovery_doc_ref": self.recovery_doc_ref,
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
            objective_name=data["objective_name"],
            objective_target=float(data["objective_target"]),
            owner_role=data["owner_role"],
            choreography_ref=data["choreography_ref"],
            slo_spec_ref=data["slo_spec_ref"],
            generated_rule_ref=data["generated_rule_ref"],
            alert_name=data["alert_name"],
            recovery_doc_ref=data["recovery_doc_ref"],
            state=OwnershipAuditState(data["state"]),
            recorded_at_utc=data["recorded_at_utc"],
        )


@dataclass(frozen=True)
class SloOwnershipAuditEntry:
    """Tamper-evident SHA-256 hash-chained audit trail entry for SLO ownership."""

    sequence: int
    previous_hash: str
    timestamp_utc: str
    card_id: str
    service_id: str
    objective_name: str
    objective_target: float
    owner_role: str
    from_state: OwnershipAuditState
    to_state: OwnershipAuditState
    choreography_ref: str
    slo_spec_ref: str
    generated_rule_ref: str
    alert_name: str
    recovery_doc_ref: str
    actor_role: str
    change_reason: str
    entry_hash: str

    @staticmethod
    def compute_hash(
        *,
        sequence: int,
        previous_hash: str,
        timestamp_utc: str,
        card_id: str,
        service_id: str,
        objective_name: str,
        objective_target: float,
        owner_role: str,
        from_state: OwnershipAuditState,
        to_state: OwnershipAuditState,
        choreography_ref: str,
        slo_spec_ref: str,
        generated_rule_ref: str,
        alert_name: str,
        recovery_doc_ref: str,
        actor_role: str,
        change_reason: str,
    ) -> str:
        payload = json.dumps(
            {
                "sequence": sequence,
                "previous_hash": previous_hash,
                "timestamp_utc": timestamp_utc,
                "card_id": card_id,
                "service_id": service_id,
                "objective_name": objective_name,
                "objective_target": objective_target,
                "owner_role": owner_role,
                "from_state": from_state.value,
                "to_state": to_state.value,
                "choreography_ref": choreography_ref,
                "slo_spec_ref": slo_spec_ref,
                "generated_rule_ref": generated_rule_ref,
                "alert_name": alert_name,
                "recovery_doc_ref": recovery_doc_ref,
                "actor_role": actor_role,
                "change_reason": change_reason,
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
            objective_name=self.objective_name,
            objective_target=self.objective_target,
            owner_role=self.owner_role,
            from_state=self.from_state,
            to_state=self.to_state,
            choreography_ref=self.choreography_ref,
            slo_spec_ref=self.slo_spec_ref,
            generated_rule_ref=self.generated_rule_ref,
            alert_name=self.alert_name,
            recovery_doc_ref=self.recovery_doc_ref,
            actor_role=self.actor_role,
            change_reason=self.change_reason,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "previous_hash": self.previous_hash,
            "timestamp_utc": self.timestamp_utc,
            "card_id": self.card_id,
            "service_id": self.service_id,
            "objective_name": self.objective_name,
            "objective_target": self.objective_target,
            "owner_role": self.owner_role,
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "choreography_ref": self.choreography_ref,
            "slo_spec_ref": self.slo_spec_ref,
            "generated_rule_ref": self.generated_rule_ref,
            "alert_name": self.alert_name,
            "recovery_doc_ref": self.recovery_doc_ref,
            "actor_role": self.actor_role,
            "change_reason": self.change_reason,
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
            objective_name=data["objective_name"],
            objective_target=float(data["objective_target"]),
            owner_role=data["owner_role"],
            from_state=OwnershipAuditState(data["from_state"]),
            to_state=OwnershipAuditState(data["to_state"]),
            choreography_ref=data["choreography_ref"],
            slo_spec_ref=data["slo_spec_ref"],
            generated_rule_ref=data["generated_rule_ref"],
            alert_name=data["alert_name"],
            recovery_doc_ref=data["recovery_doc_ref"],
            actor_role=data["actor_role"],
            change_reason=data["change_reason"],
            entry_hash=data["entry_hash"],
        )


@dataclass(frozen=True)
class OwnershipAuditOutcome:
    """Exit DTO returned after atomic SLO ownership audit trail recording."""

    record: SloOwnershipRecord
    audit_entry: SloOwnershipAuditEntry


@dataclass(frozen=True)
class AuditTrailVerification:
    """Integrity verification result for the SLO ownership audit trail."""

    valid: bool
    entry_count: int
    head_hash: str
    errors: tuple[str, ...]


@dataclass(frozen=True)
class SloOwnershipSummary:
    """Repository-wide service SLO ownership & recovery audit summary."""

    choreography_ref: str
    recorded_count: int
    validation_reports: tuple[SloValidationReport, ...]
    trail_verification: AuditTrailVerification

    @property
    def complete(self) -> bool:
        return (
            len(self.validation_reports) == 0
            and self.recorded_count > 0
            and self.trail_verification.valid
        )
