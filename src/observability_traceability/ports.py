"""Hexagonal architecture ports for observability requirements traceability."""
from __future__ import annotations

from typing import Protocol

from observability_traceability.domain import (
    IdempotentTraceabilityOutcome,
    TraceabilityAuditEntry,
    TraceabilityReviewRecord,
)


class TraceabilityEvidencePort(Protocol):
    """Secondary port for verifying observability requirements, telemetry, and verification refs."""

    def artifact_exists(self, rel_path: str) -> bool:
        """Return True if a repo-relative artifact exists inside the repository root."""

    def signal_exists(self, telemetry_ref: str, signal: str) -> bool:
        """Return True if the named alert or SLO signal is defined in telemetry_ref."""

    def discover_requirements(self) -> list[dict[str, str]]:
        """Discover observability requirement traceability candidates in the repository."""


class IdempotentTraceabilityStorePort(Protocol):
    """Secondary port for atomic idempotent persistence and SHA-256 hash-chained audit logs."""

    def get_by_idempotency_key(
        self, idempotency_key: str
    ) -> tuple[str, IdempotentTraceabilityOutcome] | None:
        """Return (payload_digest, outcome) if idempotency_key was committed, else None."""

    def head_hash(self) -> str:
        """Return the current audit chain head hash (or GENESIS_HASH if empty)."""

    def next_sequence(self) -> int:
        """Return the next monotonic 1-based audit sequence number."""

    def commit_atomic(
        self,
        idempotency_key: str,
        payload_digest: str,
        record: TraceabilityReviewRecord,
        entry: TraceabilityAuditEntry,
    ) -> None:
        """Atomically persist the traceability record, audit entry, and idempotency key."""

    def list_records(self) -> list[TraceabilityReviewRecord]:
        """Return all committed traceability records."""

    def list_audit_entries(self) -> list[TraceabilityAuditEntry]:
        """Return all committed traceability audit entries in sequence order."""


class ClockPort(Protocol):
    """Secondary port supplying UTC ISO-8601 timestamps."""

    def now_utc_iso(self) -> str:
        """Return current UTC timestamp in ISO-8601 format ending with 'Z'."""
