"""Pure domain model for platform observability requirements traceability and audit trail."""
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
    """Lifecycle states of an observability requirement traceability transition."""

    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    RECORDED = "RECORDED"
    REJECTED = "REJECTED"


ALLOWED_TRANSITIONS: dict[TraceabilityState, frozenset[TraceabilityState]] = {
    TraceabilityState.DRAFT: frozenset({TraceabilityState.VALIDATED, TraceabilityState.REJECTED}),
    TraceabilityState.VALIDATED: frozenset({TraceabilityState.RECORDED, TraceabilityState.REJECTED}),
    TraceabilityState.RECORDED: frozenset(),
    TraceabilityState.REJECTED: frozenset(),
}


class TraceabilityError(Exception):
    """Base domain exception for observability traceability failures."""


class InvalidStateTransitionError(TraceabilityError):
    """Raised when an illegal traceability state transition is attempted."""


class TraceabilityConflictError(TraceabilityError):
    """Raised when an idempotency key is reused with a conflicting payload."""


class TraceabilityConcurrencyError(TraceabilityError):
    """Raised fail-closed when an optimistic concurrency version check fails."""

    def __init__(
        self,
        *,
        requirement_id: str,
        expected_version: int,
        actual_version: int,
    ) -> None:
        self.requirement_id = requirement_id
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Concurrency conflict for requirement '{requirement_id}': "
            f"expected version {expected_version}, actual version {actual_version}"
        )


class TraceabilityValidationError(TraceabilityError):
    """Raised fail-closed when a traceability request is incomplete or out-of-policy."""

    def __init__(self, report: IncompleteRequirementReport) -> None:
        self.report = report
        codes = ", ".join(issue.code for issue in report.issues)
        super().__init__(
            f"Incomplete observability requirement '{report.requirement_id}': {codes}"
        )


def assert_valid_transition(
    from_state: TraceabilityState, to_state: TraceabilityState
) -> None:
    """Enforce allowed state transitions fail-closed."""
    if to_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
        raise InvalidStateTransitionError(
            f"Transition {from_state.value} -> {to_state.value} is not permitted"
        )


def is_safe_repo_relative_path(raw_path: str) -> bool:
    """Return True only for normalized, repo-relative paths without traversal or host leakage."""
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
    """Enforce strict anonymity: only canonical role identifiers are allowed (no emails/PII)."""
    return bool(_ROLE_PATTERN.fullmatch(actor_role))


@dataclass(frozen=True)
class ValidationIssue:
    """Single structured validation defect reported under FP2."""

    code: str
    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "message": self.message}


@dataclass(frozen=True)
class IncompleteRequirementReport:
    """Structured report of missing or invalid observability architecture evidence."""

    card_id: str
    requirement_id: str
    source: str
    indicator: str
    issues: tuple[ValidationIssue, ...]

    @property
    def complete(self) -> bool:
        return len(self.issues) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "requirement_id": self.requirement_id,
            "source": self.source,
            "indicator": self.indicator,
            "complete": self.complete,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class TraceabilityRequest:
    """Domain command to validate and atomically record an observability requirement trace."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    requirement_id: str
    choreography_ref: str
    source: str
    indicator: str
    runbook_ref: str | None
    actor_role: str
    idempotency_key: str
    expected_version: int | None = None

    def payload_digest(self) -> str:
        body: dict[str, Any] = {
            "card_id": self.card_id,
            "use_case_id": self.use_case_id,
            "feature_set_id": self.feature_set_id,
            "feature_id": self.feature_id,
            "requirement_id": self.requirement_id,
            "choreography_ref": self.choreography_ref,
            "source": self.source,
            "indicator": self.indicator,
            "runbook_ref": self.runbook_ref,
            "actor_role": self.actor_role,
        }
        if self.expected_version is not None:
            body["expected_version"] = self.expected_version
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RequirementTrace:
    """Committed traceability record linking a requirement to source, indicator, and recovery."""

    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    requirement_id: str
    choreography_ref: str
    source: str
    indicator: str
    runbook_ref: str | None
    state: TraceabilityState
    recorded_at_utc: str
    version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "use_case_id": self.use_case_id,
            "feature_set_id": self.feature_set_id,
            "feature_id": self.feature_id,
            "requirement_id": self.requirement_id,
            "choreography_ref": self.choreography_ref,
            "source": self.source,
            "indicator": self.indicator,
            "runbook_ref": self.runbook_ref,
            "state": self.state.value,
            "recorded_at_utc": self.recorded_at_utc,
            "version": self.version,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RequirementTrace:
        return cls(
            card_id=data["card_id"],
            use_case_id=data["use_case_id"],
            feature_set_id=data["feature_set_id"],
            feature_id=data["feature_id"],
            requirement_id=data["requirement_id"],
            choreography_ref=data["choreography_ref"],
            source=data["source"],
            indicator=data["indicator"],
            runbook_ref=data.get("runbook_ref"),
            state=TraceabilityState(data["state"]),
            recorded_at_utc=data["recorded_at_utc"],
            version=int(data.get("version", 1)),
        )


@dataclass(frozen=True)
class AuditEntry:
    """Immutable, SHA-256 hash-chained audit trail record of a state transition."""

    sequence: int
    previous_hash: str
    timestamp_utc: str
    card_id: str
    requirement_id: str
    from_state: TraceabilityState
    to_state: TraceabilityState
    choreography_ref: str
    source: str
    indicator: str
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
        source: str,
        indicator: str,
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
                "source": source,
                "indicator": indicator,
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
            source=self.source,
            indicator=self.indicator,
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
            "source": self.source,
            "indicator": self.indicator,
            "actor_role": self.actor_role,
            "idempotency_key": self.idempotency_key,
            "entry_hash": self.entry_hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AuditEntry:
        return cls(
            sequence=int(data["sequence"]),
            previous_hash=data["previous_hash"],
            timestamp_utc=data["timestamp_utc"],
            card_id=data["card_id"],
            requirement_id=data["requirement_id"],
            from_state=TraceabilityState(data["from_state"]),
            to_state=TraceabilityState(data["to_state"]),
            choreography_ref=data["choreography_ref"],
            source=data["source"],
            indicator=data["indicator"],
            actor_role=data["actor_role"],
            idempotency_key=data["idempotency_key"],
            entry_hash=data["entry_hash"],
        )


@dataclass(frozen=True)
class TraceabilityOutcome:
    """Exit DTO returned after atomic recording (or idempotent replay)."""

    trace: RequirementTrace
    audit_entry: AuditEntry
    replayed: bool = False


@dataclass(frozen=True)
class AuditChainVerification:
    """Result of verifying tamper-evidence of the full audit trail."""

    valid: bool
    entry_count: int
    head_hash: str
    errors: tuple[str, ...]


@dataclass(frozen=True)
class RepositoryAuditSummary:
    """Summary produced by a repository-wide observability traceability audit."""

    choreography_ref: str
    recorded_count: int
    incomplete_reports: tuple[IncompleteRequirementReport, ...]
    chain_verification: AuditChainVerification

    @property
    def complete(self) -> bool:
        return (
            len(self.incomplete_reports) == 0
            and self.recorded_count > 0
            and self.chain_verification.valid
        )
