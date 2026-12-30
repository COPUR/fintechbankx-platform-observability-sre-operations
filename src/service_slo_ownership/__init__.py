"""Service SLO ownership and recovery documentation audit trail (PLT-774)."""
from __future__ import annotations

from service_slo_ownership.adapters import (
    InMemorySloOwnershipAuditStore,
    JsonlSloOwnershipAuditStore,
    RepoSloEvidenceAdapter,
    SystemClock,
)
from service_slo_ownership.config import SloOwnershipConfig, emit_slo_audit_log
from service_slo_ownership.domain import (
    GENESIS_HASH,
    AuditTrailVerification,
    InvalidAuditTransitionError,
    OwnershipAuditOutcome,
    OwnershipAuditState,
    SloOwnershipAuditEntry,
    SloOwnershipError,
    SloOwnershipRecord,
    SloOwnershipRequest,
    SloOwnershipSummary,
    SloOwnershipValidationError,
    SloValidationIssue,
    SloValidationReport,
    assert_valid_transition,
    is_safe_repo_relative_path,
    is_valid_role,
)
from service_slo_ownership.ports import (
    ClockPort,
    SloEvidencePort,
    SloOwnershipAuditStorePort,
)
from service_slo_ownership.service import ServiceSloOwnershipService

__all__ = [
    "AuditTrailVerification",
    "ClockPort",
    "GENESIS_HASH",
    "InMemorySloOwnershipAuditStore",
    "InvalidAuditTransitionError",
    "JsonlSloOwnershipAuditStore",
    "OwnershipAuditOutcome",
    "OwnershipAuditState",
    "RepoSloEvidenceAdapter",
    "ServiceSloOwnershipService",
    "SloEvidencePort",
    "SloOwnershipAuditEntry",
    "SloOwnershipAuditStorePort",
    "SloOwnershipConfig",
    "SloOwnershipError",
    "SloOwnershipRecord",
    "SloOwnershipRequest",
    "SloOwnershipSummary",
    "SloOwnershipValidationError",
    "SloValidationIssue",
    "SloValidationReport",
    "SystemClock",
    "assert_valid_transition",
    "emit_slo_audit_log",
    "is_safe_repo_relative_path",
    "is_valid_role",
]
