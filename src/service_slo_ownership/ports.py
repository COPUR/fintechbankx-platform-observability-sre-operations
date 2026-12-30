"""Hexagonal architecture ports for service SLO ownership input validation."""
from __future__ import annotations

from typing import Any, Protocol

from service_slo_ownership.domain import (
    OwnershipAuditEntry,
    ServiceSloOwnershipRecord,
)


class SloEvidencePort(Protocol):
    """Outbound port for verifying SLO specs and recovery runbooks in the repository."""

    def artifact_exists(self, rel_path: str) -> bool:
        """Return True if a repo-relative architecture artifact exists."""

    def slo_spec_matches(
        self,
        slo_spec_ref: str,
        *,
        service_id: str,
        owner_role: str,
        slo_name: str,
    ) -> bool:
        """Return True if slo_spec_ref declares matching service_id, owner, and slo_name."""

    def runbook_has_recovery_sections(self, runbook_ref: str) -> bool:
        """Return True if the runbook contains required Diagnose, Mitigate, and Escalate sections."""

    def discover_service_slos(self) -> list[dict[str, Any]]:
        """Discover service SLO definitions and their linked recovery runbooks."""


class OwnershipAuditStorePort(Protocol):
    """Outbound port for atomic persistence of validated SLO ownership records."""

    def head_hash(self) -> str:
        """Return the current head hash of the audit chain (or GENESIS_HASH)."""

    def next_sequence(self) -> int:
        """Return the next monotonic 1-indexed sequence number."""

    def commit_atomic(
        self,
        record: ServiceSloOwnershipRecord,
        entry: OwnershipAuditEntry,
    ) -> None:
        """Persist ownership record and audit entry atomically."""

    def list_records(self) -> list[ServiceSloOwnershipRecord]:
        """Return all committed ownership records in commit order."""

    def list_audit_entries(self) -> list[OwnershipAuditEntry]:
        """Return all committed audit entries in sequence order."""


class ClockPort(Protocol):
    """Outbound port providing UTC ISO-8601 timestamps."""

    def now_utc_iso(self) -> str:
        """Return current UTC timestamp in ISO-8601 format."""
