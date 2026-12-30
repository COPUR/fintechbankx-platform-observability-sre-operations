"""Hexagonal architecture ports for service SLO ownership and concurrency."""
from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any, Protocol

from service_slo_ownership.domain import (
    SloOwnershipAuditEntry,
    SloOwnershipOutcome,
    SloOwnershipRecord,
)


class SloEvidencePort(Protocol):
    """Outbound port for discovering and verifying SLO specs and recovery runbooks."""

    def artifact_exists(self, rel_path: str) -> bool:
        """Return True if a repo-relative artifact exists."""

    def slo_exists(self, slo_spec_ref: str, slo_name: str) -> bool:
        """Return True if slo_name is declared in slo_spec_ref."""

    def discover_service_objectives(self) -> list[dict[str, Any]]:
        """Discover all service objectives, owners, and recovery runbooks across slo/*.yaml."""


class ConcurrentOwnershipStorePort(Protocol):
    """Outbound port providing concurrency-safe CAS persistence for SLO ownership."""

    def lock(self) -> AbstractContextManager[None]:
        """Acquire a re-entrant mutual-exclusion lock for atomic read-check-write."""

    def get_by_idempotency_key(
        self, idempotency_key: str
    ) -> tuple[str, SloOwnershipOutcome] | None:
        """Return (payload_digest, outcome) for a committed idempotency key, or None."""

    def current_version(self, objective_key: str) -> int:
        """Return the current optimistic-locking version for objective_key (0 if new)."""

    def get_latest_record(self, objective_key: str) -> SloOwnershipRecord | None:
        """Return the latest committed record for objective_key, or None."""

    def head_hash(self) -> str:
        """Return the current head hash of the audit chain (or GENESIS_HASH)."""

    def next_sequence(self) -> int:
        """Return the next monotonic 1-indexed audit sequence number."""

    def commit_atomic_cas(
        self,
        idempotency_key: str,
        payload_digest: str,
        expected_version: int,
        record: SloOwnershipRecord,
        entry: SloOwnershipAuditEntry,
    ) -> None:
        """Atomically verify expected_version and persist record + audit entry."""

    def list_records(self) -> list[SloOwnershipRecord]:
        """Return all committed ownership records in commit order."""

    def list_audit_entries(self) -> list[SloOwnershipAuditEntry]:
        """Return all committed audit entries in sequence order."""


class ClockPort(Protocol):
    """Outbound port providing UTC ISO-8601 timestamps."""

    def now_utc_iso(self) -> str:
        """Return current UTC timestamp in ISO-8601 format."""
