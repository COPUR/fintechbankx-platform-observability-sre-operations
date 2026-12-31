"""Hexagonal architecture ports for failure-mode continuity review."""
from __future__ import annotations

import pathlib
from contextlib import AbstractContextManager
from typing import Protocol

from failure_mode_continuity.domain import (
    AuditTrailExport,
    ContinuityAuditEntry,
    FailureModeReviewRecord,
    IdempotentReviewOutcome,
)


class ContinuityEvidencePort(Protocol):
    """Outbound port for verifying detection and recovery evidence artifacts."""

    def artifact_exists(self, rel_path: str) -> bool:
        """Return True if a repo-relative architecture artifact exists."""

    def signal_exists(self, detection_ref: str, signal: str) -> bool:
        """Return True if the detection signal is defined in detection_ref."""

    def discover_failure_modes(self) -> list[dict[str, str]]:
        """Discover alert-backed failure modes and their recovery runbooks."""


class IdempotentAuditStorePort(Protocol):
    """Outbound port for concurrency-safe, atomic, idempotent persistence of continuity reviews."""

    def lock(self) -> AbstractContextManager[None]:
        """Acquire a re-entrant mutual-exclusion lock for atomic read-check-write."""

    def get_by_idempotency_key(
        self, idempotency_key: str
    ) -> tuple[str, IdempotentReviewOutcome] | None:
        """Return (payload_digest, outcome) for a committed idempotency key, or None."""

    def current_version(self, failure_mode_id: str) -> int:
        """Return the current optimistic-locking version for failure_mode_id (0 if new)."""

    def get_latest_record(self, failure_mode_id: str) -> FailureModeReviewRecord | None:
        """Return the latest committed record for failure_mode_id, or None."""

    def head_hash(self) -> str:
        """Return the current head hash of the audit chain (or GENESIS_HASH)."""

    def next_sequence(self) -> int:
        """Return the next monotonic 1-indexed sequence number."""

    def commit_atomic(
        self,
        idempotency_key: str,
        payload_digest: str,
        record: FailureModeReviewRecord,
        entry: ContinuityAuditEntry,
    ) -> None:
        """Persist review record, audit entry, and idempotency key atomically."""

    def commit_atomic_cas(
        self,
        idempotency_key: str,
        payload_digest: str,
        expected_version: int | None,
        record: FailureModeReviewRecord,
        entry: ContinuityAuditEntry,
    ) -> None:
        """Verify expected_version (if given) and persist record + audit entry atomically."""

    def list_records(self) -> list[FailureModeReviewRecord]:
        """Return all committed review records in commit order."""

    def list_audit_entries(self) -> list[ContinuityAuditEntry]:
        """Return all committed audit entries in sequence order."""


class ClockPort(Protocol):
    """Outbound port providing UTC ISO-8601 timestamps."""

    def now_utc_iso(self) -> str:
        """Return current UTC timestamp in ISO-8601 format."""


class AuditTrailExporterPort(Protocol):
    """Outbound port for atomic export and loading of tamper-evident audit trails."""

    def write_export(self, file_path: pathlib.Path, export: AuditTrailExport) -> None:
        """Persist an AuditTrailExport atomically to file_path."""

    def read_export(self, file_path: pathlib.Path) -> AuditTrailExport:
        """Load an AuditTrailExport from file_path."""
