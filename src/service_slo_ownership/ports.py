"""Hexagonal architecture ports for service SLO ownership audit trail."""
from __future__ import annotations

from typing import Any, Protocol

from service_slo_ownership.domain import (
    SloOwnershipAuditEntry,
    SloOwnershipRecord,
)


class SloEvidencePort(Protocol):
    """Outbound port for verifying SLO specs, generated rules, and recovery runbooks."""

    def artifact_exists(self, rel_path: str) -> bool:
        """Return True if a repo-relative artifact exists."""

    def alert_exists(self, generated_rule_ref: str, alert_name: str) -> bool:
        """Return True if alert_name is declared in generated_rule_ref."""

    def recovery_doc_complete(self, recovery_doc_ref: str) -> bool:
        """Return True if recovery runbook exists and contains Diagnose/Mitigate/Escalate."""

    def discover_service_objectives(self) -> list[dict[str, Any]]:
        """Discover service SLO definitions, owners, rules, and recovery runbooks."""


class SloOwnershipAuditStorePort(Protocol):
    """Outbound port for atomic, append-only persistence of SLO ownership audit trail."""

    def head_hash(self) -> str:
        """Return the current head hash of the audit trail (or GENESIS_HASH)."""

    def next_sequence(self) -> int:
        """Return the next monotonic 1-indexed sequence number."""

    def append_atomic(
        self,
        record: SloOwnershipRecord,
        entry: SloOwnershipAuditEntry,
    ) -> None:
        """Persist ownership record and hash-chained audit entry atomically."""

    def list_records(self) -> list[SloOwnershipRecord]:
        """Return all committed ownership records in commit order."""

    def list_audit_entries(self) -> list[SloOwnershipAuditEntry]:
        """Return all committed audit trail entries in sequence order."""


class ClockPort(Protocol):
    """Outbound port providing UTC ISO-8601 timestamps."""

    def now_utc_iso(self) -> str:
        """Return current UTC timestamp in ISO-8601 format."""
