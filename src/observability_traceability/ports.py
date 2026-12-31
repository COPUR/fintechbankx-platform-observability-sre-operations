"""Hexagonal architecture ports for observability requirements traceability."""
from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Protocol

from observability_traceability.domain import (
    AuditEntry,
    RequirementTrace,
    TraceabilityOutcome,
)


class EvidenceRepositoryPort(Protocol):
    """Outbound port for reading and discovering observability architecture evidence."""

    def artifact_exists(self, rel_path: str) -> bool:
        """Return True if a repo-relative architecture artifact exists."""

    def indicator_exists(self, source_path: str, indicator: str) -> bool:
        """Return True if the declared indicator is present in the source artifact."""

    def discover_requirements(self) -> list[dict[str, str | None]]:
        """Discover observability requirement candidates across the repository."""


class AuditStorePort(Protocol):
    """Outbound port for concurrency-safe, atomic persistence of traces and hash-chained audit entries."""

    def lock(self) -> AbstractContextManager[None]:
        """Acquire a re-entrant mutual-exclusion lock for atomic read-check-write."""

    def get_by_idempotency_key(
        self, idempotency_key: str
    ) -> tuple[str, TraceabilityOutcome] | None:
        """Return (payload_digest, outcome) for an existing idempotency key, or None."""

    def current_version(self, requirement_id: str) -> int:
        """Return the current optimistic-locking version for requirement_id (0 if new)."""

    def get_latest_trace(self, requirement_id: str) -> RequirementTrace | None:
        """Return the latest committed trace for requirement_id, or None."""

    def head_hash(self) -> str:
        """Return the current head hash of the audit chain (or GENESIS_HASH)."""

    def next_sequence(self) -> int:
        """Return the next monotonic audit sequence number (1-indexed)."""

    def commit_atomic(
        self,
        idempotency_key: str,
        payload_digest: str,
        trace: RequirementTrace,
        entry: AuditEntry,
    ) -> None:
        """Persist trace, audit entry, and idempotency record atomically."""

    def commit_atomic_cas(
        self,
        idempotency_key: str,
        payload_digest: str,
        expected_version: int | None,
        trace: RequirementTrace,
        entry: AuditEntry,
    ) -> None:
        """Verify expected_version (if given) and persist trace + audit entry atomically."""

    def list_traces(self) -> list[RequirementTrace]:
        """Return all committed requirement traces in commit order."""

    def list_audit_entries(self) -> list[AuditEntry]:
        """Return all committed audit entries in sequence order."""


class ClockPort(Protocol):
    """Outbound port providing UTC ISO-8601 timestamps."""

    def now_utc_iso(self) -> str:
        """Return the current UTC timestamp in ISO-8601 format."""
