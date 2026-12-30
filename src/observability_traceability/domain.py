"""Pure domain model for platform observability requirements traceability, audit trail, and input validation."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

GENESIS_HASH = "0" * 64
MAX_IDENTIFIER_LENGTH = 128
MAX_INDICATOR_LENGTH = 256
MAX_PATH_LENGTH = 256
MAX_IDEMPOTENCY_KEY_LENGTH = 256
_ROLE_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")

_IDENTIFIER_FIELDS: tuple[str, ...] = (
    "card_id",
    "use_case_id",
    "feature_set_id",
    "feature_id",
    "requirement_id",
)
_REQUIRED_PATH_FIELDS: tuple[str, ...] = (
    "choreography_ref",
    "source",
)
REQUIRED_TRACEABILITY_REQUEST_FIELDS: frozenset[str] = frozenset(
    {
        *_IDENTIFIER_FIELDS,
        *_REQUIRED_PATH_FIELDS,
        "indicator",
        "actor_role",
        "idempotency_key",
    }
)
ALLOWED_TRACEABILITY_REQUEST_FIELDS: frozenset[str] = REQUIRED_TRACEABILITY_REQUEST_FIELDS | {
    "runbook_ref"
}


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


class TraceabilityValidationError(TraceabilityError):
    """Raised fail-closed when a traceability request is incomplete or out-of-policy."""

    def __init__(self, report: IncompleteRequirementReport) -> None:
        self.report = report
        codes = ", ".join(issue.code for issue in report.issues)
        super().__init__(
            f"Incomplete observability requirement '{report.requirement_id}': {codes}"
        )


@dataclass(frozen=True)
class TraceabilityInputIssue:
    """Single structured input validation defect (PLT-797)."""

    code: str
    field: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "message": self.message}


@dataclass(frozen=True)
class TraceabilityInputReport:
    """Structured fail-closed input validation report."""

    valid: bool
    issues: tuple[TraceabilityInputIssue, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "issues": [issue.to_dict() for issue in self.issues],
        }


class TraceabilityInputError(TraceabilityError):
    """Raised fail-closed when raw traceability input or configuration is malformed."""

    def __init__(self, report: TraceabilityInputReport) -> None:
        self.report = report
        codes = ", ".join(issue.code for issue in report.issues)
        super().__init__(f"Traceability input validation failed: {codes}")


def assert_valid_transition(
    from_state: TraceabilityState, to_state: TraceabilityState
) -> None:
    """Enforce allowed state transitions fail-closed."""
    if to_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
        raise InvalidStateTransitionError(
            f"Transition {from_state.value} -> {to_state.value} is not permitted"
        )


def has_control_characters(value: str) -> bool:
    """Return True if value contains ASCII control characters (0x00-0x1F or 0x7F)."""
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def is_safe_repo_relative_path(raw_path: str) -> bool:
    """Return True only for normalized, repo-relative paths without traversal or host leakage."""
    if not raw_path or raw_path.strip() != raw_path:
        return False
    if len(raw_path) > MAX_PATH_LENGTH or has_control_characters(raw_path) or "\\" in raw_path:
        return False
    if raw_path.startswith("/") or raw_path.startswith("~") or _DRIVE_PATTERN.match(raw_path):
        return False
    parts = raw_path.split("/")
    if any(part in ("", ".", "..") or len(part) > 255 for part in parts):
        return False
    return True


def is_valid_actor_role(actor_role: str) -> bool:
    """Enforce strict anonymity: only canonical role identifiers are allowed (no emails/PII)."""
    return bool(_ROLE_PATTERN.fullmatch(actor_role))


def is_valid_identifier(value: str, *, max_length: int = MAX_IDENTIFIER_LENGTH) -> bool:
    """Return True for bounded, trimmed, control-free domain identifiers."""
    if not value or value.strip() != value or len(value) > max_length:
        return False
    if has_control_characters(value):
        return False
    return bool(_IDENTIFIER_PATTERN.fullmatch(value))


def is_valid_idempotency_key(
    value: str, *, max_length: int = MAX_IDEMPOTENCY_KEY_LENGTH
) -> bool:
    """Return True for bounded, trimmed, control-free idempotency keys."""
    return is_valid_identifier(value, max_length=max_length)


def _validate_string_field(
    field_name: str,
    value: Any,
    *,
    max_length: int,
    issues: list[TraceabilityInputIssue],
) -> str | None:
    if not isinstance(value, str):
        issues.append(
            TraceabilityInputIssue(
                "INVALID_FIELD_TYPE",
                field_name,
                f"{field_name} must be a string",
            )
        )
        return None
    if has_control_characters(value):
        issues.append(
            TraceabilityInputIssue(
                "CONTROL_CHARACTER_FORBIDDEN",
                field_name,
                f"{field_name} must not contain control characters",
            )
        )
        return None
    if not value:
        issues.append(
            TraceabilityInputIssue(
                "EMPTY_FIELD",
                field_name,
                f"{field_name} must be non-empty",
            )
        )
        return None
    if value.strip() != value:
        issues.append(
            TraceabilityInputIssue(
                "UNTRIMMED_WHITESPACE",
                field_name,
                f"{field_name} must not have leading or trailing whitespace",
            )
        )
        return None
    if len(value) > max_length:
        issues.append(
            TraceabilityInputIssue(
                "FIELD_TOO_LONG",
                field_name,
                f"{field_name} exceeds maximum length of {max_length}",
            )
        )
        return None
    return value


def _validate_traceability_fields(
    data: Mapping[str, Any],
    *,
    strict_anonymity: bool,
) -> list[TraceabilityInputIssue]:
    issues: list[TraceabilityInputIssue] = []

    for field_name in _IDENTIFIER_FIELDS:
        if field_name not in data:
            continue
        checked = _validate_string_field(
            field_name,
            data[field_name],
            max_length=MAX_IDENTIFIER_LENGTH,
            issues=issues,
        )
        if checked is not None and not _IDENTIFIER_PATTERN.fullmatch(checked):
            issues.append(
                TraceabilityInputIssue(
                    "INVALID_IDENTIFIER_FORMAT",
                    field_name,
                    f"{field_name} contains disallowed characters",
                )
            )

    for field_name in _REQUIRED_PATH_FIELDS:
        if field_name not in data:
            continue
        checked = _validate_string_field(
            field_name,
            data[field_name],
            max_length=MAX_PATH_LENGTH,
            issues=issues,
        )
        if checked is not None and not is_safe_repo_relative_path(checked):
            issues.append(
                TraceabilityInputIssue(
                    "INVALID_PATH",
                    field_name,
                    f"{field_name} must be a normalized repo-relative path",
                )
            )

    if "indicator" in data:
        _validate_string_field(
            "indicator",
            data["indicator"],
            max_length=MAX_INDICATOR_LENGTH,
            issues=issues,
        )

    if "runbook_ref" in data and data["runbook_ref"] is not None:
        checked_rb = _validate_string_field(
            "runbook_ref",
            data["runbook_ref"],
            max_length=MAX_PATH_LENGTH,
            issues=issues,
        )
        if checked_rb is not None and not is_safe_repo_relative_path(checked_rb):
            issues.append(
                TraceabilityInputIssue(
                    "INVALID_PATH",
                    "runbook_ref",
                    "runbook_ref must be a normalized repo-relative path",
                )
            )

    if "idempotency_key" in data:
        checked_key = _validate_string_field(
            "idempotency_key",
            data["idempotency_key"],
            max_length=MAX_IDEMPOTENCY_KEY_LENGTH,
            issues=issues,
        )
        if checked_key is not None and not _IDENTIFIER_PATTERN.fullmatch(checked_key):
            issues.append(
                TraceabilityInputIssue(
                    "INVALID_IDEMPOTENCY_KEY",
                    "idempotency_key",
                    "idempotency_key contains disallowed characters",
                )
            )

    if "actor_role" in data:
        checked_role = _validate_string_field(
            "actor_role",
            data["actor_role"],
            max_length=MAX_IDENTIFIER_LENGTH,
            issues=issues,
        )
        if (
            checked_role is not None
            and strict_anonymity
            and not is_valid_actor_role(checked_role)
        ):
            issues.append(
                TraceabilityInputIssue(
                    "ANONYMITY_VIOLATION",
                    "actor_role",
                    "actor_role must be a canonical role identifier without personal identity",
                )
            )

    return issues


def parse_traceability_request(
    payload: Any,
    *,
    strict_anonymity: bool = True,
) -> TraceabilityRequest:
    """Strictly parse and validate a raw mapping into TraceabilityRequest fail-closed."""
    if not isinstance(payload, Mapping):
        raise TraceabilityInputError(
            TraceabilityInputReport(
                valid=False,
                issues=(
                    TraceabilityInputIssue(
                        "INVALID_PAYLOAD_TYPE",
                        "payload",
                        "traceability request payload must be a JSON object/mapping",
                    ),
                ),
            )
        )

    issues: list[TraceabilityInputIssue] = []
    keys = set(payload.keys())
    for extra in sorted(str(k) for k in keys - ALLOWED_TRACEABILITY_REQUEST_FIELDS):
        issues.append(
            TraceabilityInputIssue(
                "UNKNOWN_FIELD",
                extra,
                f"unexpected field '{extra}' is not allowed",
            )
        )
    for missing in sorted(REQUIRED_TRACEABILITY_REQUEST_FIELDS - keys):
        issues.append(
            TraceabilityInputIssue(
                "MISSING_FIELD",
                missing,
                f"required field '{missing}' is missing",
            )
        )

    issues.extend(_validate_traceability_fields(payload, strict_anonymity=strict_anonymity))
    if issues:
        raise TraceabilityInputError(TraceabilityInputReport(valid=False, issues=tuple(issues)))

    return TraceabilityRequest(
        card_id=payload["card_id"],
        use_case_id=payload["use_case_id"],
        feature_set_id=payload["feature_set_id"],
        feature_id=payload["feature_id"],
        requirement_id=payload["requirement_id"],
        choreography_ref=payload["choreography_ref"],
        source=payload["source"],
        indicator=payload["indicator"],
        runbook_ref=payload.get("runbook_ref"),
        actor_role=payload["actor_role"],
        idempotency_key=payload["idempotency_key"],
    )


def validate_traceability_request_input(
    request: TraceabilityRequest,
    *,
    strict_anonymity: bool = True,
) -> TraceabilityInputReport:
    """Validate an already-constructed TraceabilityRequest against input hygiene rules."""
    data = {
        "card_id": request.card_id,
        "use_case_id": request.use_case_id,
        "feature_set_id": request.feature_set_id,
        "feature_id": request.feature_id,
        "requirement_id": request.requirement_id,
        "choreography_ref": request.choreography_ref,
        "source": request.source,
        "indicator": request.indicator,
        "runbook_ref": request.runbook_ref,
        "actor_role": request.actor_role,
        "idempotency_key": request.idempotency_key,
    }
    issues = _validate_traceability_fields(data, strict_anonymity=strict_anonymity)
    return TraceabilityInputReport(valid=len(issues) == 0, issues=tuple(issues))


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

    def payload_digest(self) -> str:
        canonical = json.dumps(
            {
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
            },
            sort_keys=True,
            separators=(",", ":"),
        )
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
