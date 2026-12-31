"""Application service for idempotent failure-mode continuity reviews (FP1 & FP2)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from failure_mode_continuity.domain import (
    AUDIT_EXPORT_SCHEMA_VERSION,
    ArchitectureGapError,
    ArchitectureGapIssue,
    ArchitectureGapReport,
    AuditChainVerification,
    AuditTrailExport,
    AuditTrailIntegrityError,
    AuditTrailQuery,
    AuditTrailSnapshot,
    ConcurrencyConflictError,
    ContinuityAuditEntry,
    ContinuityAuditSummary,
    FailureModeReviewRecord,
    FailureModeReviewRequest,
    IdempotencyConflictError,
    IdempotentReviewOutcome,
    ReviewState,
    assert_valid_transition,
    is_safe_repo_relative_path,
    is_valid_actor_role,
    verify_audit_entries,
    verify_audit_trail_export,
)
from failure_mode_continuity.ports import (
    ClockPort,
    ContinuityEvidencePort,
    IdempotentAuditStorePort,
)


class FailureModeContinuityService:
    """Orchestrates fail-closed gap checks, idempotent replay, and atomic audit recording."""

    def __init__(
        self,
        *,
        evidence_repo: ContinuityEvidencePort,
        audit_store: IdempotentAuditStorePort,
        clock: ClockPort,
        strict_anonymity: bool = True,
    ) -> None:
        self.evidence_repo = evidence_repo
        self.audit_store = audit_store
        self.clock = clock
        self.strict_anonymity = strict_anonymity

    def validate_review(self, request: FailureModeReviewRequest) -> ArchitectureGapReport:
        """FP2: Validate detection & recovery evidence with zero state writes (0 W)."""
        issues: list[ArchitectureGapIssue] = []

        if not request.card_id.strip():
            issues.append(ArchitectureGapIssue("MISSING_CARD_ID", "card_id", "card_id is required"))
        if not request.use_case_id.strip():
            issues.append(
                ArchitectureGapIssue("MISSING_USE_CASE_ID", "use_case_id", "use_case_id is required")
            )
        if not request.feature_set_id.strip():
            issues.append(
                ArchitectureGapIssue(
                    "MISSING_FEATURE_SET_ID", "feature_set_id", "feature_set_id is required"
                )
            )
        if not request.feature_id.strip():
            issues.append(
                ArchitectureGapIssue("MISSING_FEATURE_ID", "feature_id", "feature_id is required")
            )
        if not request.failure_mode_id.strip():
            issues.append(
                ArchitectureGapIssue(
                    "MISSING_FAILURE_MODE_ID", "failure_mode_id", "failure_mode_id is required"
                )
            )
        if not request.idempotency_key.strip():
            issues.append(
                ArchitectureGapIssue(
                    "MISSING_IDEMPOTENCY_KEY", "idempotency_key", "idempotency_key is required"
                )
            )
        if request.rto_seconds <= 0:
            issues.append(
                ArchitectureGapIssue("INVALID_RTO", "rto_seconds", "rto_seconds must be positive")
            )
        if request.expected_version is not None and (
            isinstance(request.expected_version, bool)
            or not isinstance(request.expected_version, int)
            or request.expected_version < 0
        ):
            issues.append(
                ArchitectureGapIssue(
                    "INVALID_EXPECTED_VERSION",
                    "expected_version",
                    "expected_version must be a non-negative integer",
                )
            )
        if self.strict_anonymity and not is_valid_actor_role(request.actor_role):
            issues.append(
                ArchitectureGapIssue(
                    "ANONYMITY_VIOLATION",
                    "actor_role",
                    "actor_role must be a canonical role identifier without personal identity",
                )
            )

        choreography = request.choreography_ref.strip()
        if not choreography:
            issues.append(
                ArchitectureGapIssue(
                    "MISSING_CHOREOGRAPHY_REF", "choreography_ref", "choreography_ref is required"
                )
            )
        elif not is_safe_repo_relative_path(choreography):
            issues.append(
                ArchitectureGapIssue(
                    "INVALID_PATH",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' must be repo-relative",
                )
            )
        elif not self.evidence_repo.artifact_exists(choreography):
            issues.append(
                ArchitectureGapIssue(
                    "CHOREOGRAPHY_REF_NOT_FOUND",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' does not exist",
                )
            )

        detection = request.detection_ref.strip()
        detection_valid = False
        if not detection:
            issues.append(
                ArchitectureGapIssue(
                    "MISSING_DETECTION_EVIDENCE",
                    "detection_ref",
                    "detection evidence path is required",
                )
            )
        elif not is_safe_repo_relative_path(detection):
            issues.append(
                ArchitectureGapIssue(
                    "INVALID_PATH", "detection_ref", f"detection_ref '{detection}' is invalid"
                )
            )
        elif not self.evidence_repo.artifact_exists(detection):
            issues.append(
                ArchitectureGapIssue(
                    "DETECTION_NOT_FOUND",
                    "detection_ref",
                    f"detection artifact '{detection}' does not exist",
                )
            )
        else:
            detection_valid = True

        signal = request.detection_signal.strip()
        if not signal:
            issues.append(
                ArchitectureGapIssue(
                    "MISSING_DETECTION_SIGNAL",
                    "detection_signal",
                    "detection_signal is required",
                )
            )
        elif detection_valid and not self.evidence_repo.signal_exists(detection, signal):
            issues.append(
                ArchitectureGapIssue(
                    "SIGNAL_NOT_FOUND_IN_DETECTION",
                    "detection_signal",
                    f"signal '{signal}' not found in '{detection}'",
                )
            )

        recovery = request.recovery_ref.strip()
        if not recovery:
            issues.append(
                ArchitectureGapIssue(
                    "MISSING_RECOVERY_EVIDENCE",
                    "recovery_ref",
                    "recovery evidence path (runbook or drill) is required",
                )
            )
        elif not is_safe_repo_relative_path(recovery):
            issues.append(
                ArchitectureGapIssue(
                    "INVALID_PATH", "recovery_ref", f"recovery_ref '{recovery}' is invalid"
                )
            )
        elif not self.evidence_repo.artifact_exists(recovery):
            issues.append(
                ArchitectureGapIssue(
                    "RECOVERY_NOT_FOUND",
                    "recovery_ref",
                    f"recovery artifact '{recovery}' does not exist",
                )
            )

        return ArchitectureGapReport(
            card_id=request.card_id,
            failure_mode_id=request.failure_mode_id,
            detection_ref=request.detection_ref,
            recovery_ref=request.recovery_ref,
            issues=tuple(issues),
        )

    def process_review(self, request: FailureModeReviewRequest) -> IdempotentReviewOutcome:
        """FP1: Concurrency-safe, idempotent, optimistic-locked atomic continuity review."""
        digest = request.payload_digest()
        with self.audit_store.lock():
            existing = self.audit_store.get_by_idempotency_key(request.idempotency_key)
            if existing is not None:
                existing_digest, existing_outcome = existing
                if existing_digest != digest:
                    raise IdempotencyConflictError(
                        f"Idempotency key '{request.idempotency_key}' already committed with different payload"
                    )
                return IdempotentReviewOutcome(
                    record=existing_outcome.record,
                    audit_entry=existing_outcome.audit_entry,
                    replayed=True,
                )

            state = ReviewState.DRAFT
            report = self.validate_review(request)
            if not report.complete:
                assert_valid_transition(state, ReviewState.REJECTED)
                raise ArchitectureGapError(report)

            actual_version = self.audit_store.current_version(request.failure_mode_id)
            if (
                request.expected_version is not None
                and actual_version != request.expected_version
            ):
                raise ConcurrencyConflictError(
                    failure_mode_id=request.failure_mode_id,
                    expected_version=request.expected_version,
                    actual_version=actual_version,
                )

            assert_valid_transition(state, ReviewState.VALIDATED)
            state = ReviewState.VALIDATED
            assert_valid_transition(state, ReviewState.RECORDED)

            next_version = actual_version + 1
            timestamp_utc = self.clock.now_utc_iso()
            sequence = self.audit_store.next_sequence()
            previous_hash = self.audit_store.head_hash()
            entry_hash = ContinuityAuditEntry.compute_hash(
                sequence=sequence,
                previous_hash=previous_hash,
                timestamp_utc=timestamp_utc,
                card_id=request.card_id,
                failure_mode_id=request.failure_mode_id,
                from_state=state,
                to_state=ReviewState.RECORDED,
                choreography_ref=request.choreography_ref,
                detection_ref=request.detection_ref,
                detection_signal=request.detection_signal,
                recovery_ref=request.recovery_ref,
                actor_role=request.actor_role,
                idempotency_key=request.idempotency_key,
            )
            record = FailureModeReviewRecord(
                card_id=request.card_id,
                use_case_id=request.use_case_id,
                feature_set_id=request.feature_set_id,
                feature_id=request.feature_id,
                failure_mode_id=request.failure_mode_id,
                choreography_ref=request.choreography_ref,
                detection_ref=request.detection_ref,
                detection_signal=request.detection_signal,
                recovery_ref=request.recovery_ref,
                rto_seconds=request.rto_seconds,
                state=ReviewState.RECORDED,
                recorded_at_utc=timestamp_utc,
                version=next_version,
            )
            entry = ContinuityAuditEntry(
                sequence=sequence,
                previous_hash=previous_hash,
                timestamp_utc=timestamp_utc,
                card_id=request.card_id,
                failure_mode_id=request.failure_mode_id,
                from_state=state,
                to_state=ReviewState.RECORDED,
                choreography_ref=request.choreography_ref,
                detection_ref=request.detection_ref,
                detection_signal=request.detection_signal,
                recovery_ref=request.recovery_ref,
                actor_role=request.actor_role,
                idempotency_key=request.idempotency_key,
                entry_hash=entry_hash,
            )
            self.audit_store.commit_atomic_cas(
                request.idempotency_key,
                digest,
                request.expected_version,
                record,
                entry,
            )
            return IdempotentReviewOutcome(record=record, audit_entry=entry, replayed=False)

    def process_reviews_concurrent(
        self,
        requests: list[FailureModeReviewRequest],
        *,
        max_workers: int = 4,
    ) -> list[IdempotentReviewOutcome]:
        """Process a batch of continuity reviews concurrently with bounded worker threads."""
        if max_workers <= 0:
            raise ValueError("max_workers must be positive")
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            return list(pool.map(self.process_review, requests))

    def verify_audit_chain(self) -> AuditChainVerification:
        """Verify monotonic sequence, previous_hash linkage, and SHA-256 entry hashes."""
        return verify_audit_entries(
            self.audit_store.list_audit_entries(),
            strict_anonymity=False,
        )

    def verify_audit_trail(self) -> AuditChainVerification:
        """Verify hash chain, record-to-audit consistency, and strict anonymity invariants."""
        entries = self.audit_store.list_audit_entries()
        records = self.audit_store.list_records()
        chain_result = verify_audit_entries(
            entries,
            strict_anonymity=self.strict_anonymity,
        )
        errors = list(chain_result.errors)

        if len(records) != len(entries):
            errors.append(
                f"record count ({len(records)}) does not match audit entry count ({len(entries)})"
            )
        else:
            for idx, (record, entry) in enumerate(zip(records, entries), start=1):
                if (
                    record.card_id != entry.card_id
                    or record.failure_mode_id != entry.failure_mode_id
                    or record.choreography_ref != entry.choreography_ref
                    or record.detection_ref != entry.detection_ref
                    or record.detection_signal != entry.detection_signal
                    or record.recovery_ref != entry.recovery_ref
                    or record.recorded_at_utc != entry.timestamp_utc
                ):
                    errors.append(
                        f"record mismatch at sequence {idx} for failure mode '{entry.failure_mode_id}'"
                    )

        return AuditChainVerification(
            valid=len(errors) == 0,
            entry_count=len(entries),
            head_hash=chain_result.head_hash,
            errors=tuple(errors),
        )

    def require_valid_audit_trail(self) -> AuditChainVerification:
        """Verify the full audit trail and raise AuditTrailIntegrityError fail-closed on defects."""
        verification = self.verify_audit_trail()
        if not verification.valid:
            raise AuditTrailIntegrityError(verification)
        return verification

    def require_valid_audit_trail_export(
        self, payload: dict[str, Any]
    ) -> AuditChainVerification:
        """Verify an exported audit trail payload and fail closed on any tampering."""
        verification = verify_audit_trail_export(
            payload, strict_anonymity=self.strict_anonymity
        )
        if not verification.valid:
            raise AuditTrailIntegrityError(verification)
        return verification

    def query_audit_trail(self, query: AuditTrailQuery) -> AuditTrailSnapshot:
        """Query committed audit entries with fail-closed filter validation and snapshot digest."""
        query.validate(strict_anonymity=self.strict_anonymity)
        all_entries = self.audit_store.list_audit_entries()
        verification = self.verify_audit_trail()

        filtered: list[ContinuityAuditEntry] = []
        for entry in all_entries:
            if query.card_id is not None and entry.card_id != query.card_id:
                continue
            if (
                query.failure_mode_id is not None
                and entry.failure_mode_id != query.failure_mode_id
            ):
                continue
            if query.actor_role is not None and entry.actor_role != query.actor_role:
                continue
            if query.from_sequence is not None and entry.sequence < query.from_sequence:
                continue
            if query.to_sequence is not None and entry.sequence > query.to_sequence:
                continue
            filtered.append(entry)
            if query.limit is not None and len(filtered) >= query.limit:
                break

        result_entries = tuple(filtered)
        snapshot_digest = AuditTrailSnapshot.compute_digest(
            entries=result_entries,
            total_entries=len(all_entries),
            head_hash=verification.head_hash,
            chain_valid=verification.valid,
        )
        return AuditTrailSnapshot(
            entries=result_entries,
            total_entries=len(all_entries),
            head_hash=verification.head_hash,
            chain_valid=verification.valid,
            snapshot_digest=snapshot_digest,
        )

    def export_audit_trail(
        self,
        *,
        card_id: str,
        choreography_ref: str,
    ) -> AuditTrailExport:
        """Build a tamper-evident AuditTrailExport after verifying chain integrity."""
        verification = self.require_valid_audit_trail()
        entries = tuple(self.audit_store.list_audit_entries())
        exported_at_utc = self.clock.now_utc_iso()
        export_digest = AuditTrailExport.compute_digest(
            schema_version=AUDIT_EXPORT_SCHEMA_VERSION,
            exported_at_utc=exported_at_utc,
            card_id=card_id,
            choreography_ref=choreography_ref,
            entry_count=len(entries),
            head_hash=verification.head_hash,
            entries=entries,
        )
        return AuditTrailExport(
            schema_version=AUDIT_EXPORT_SCHEMA_VERSION,
            exported_at_utc=exported_at_utc,
            card_id=card_id,
            choreography_ref=choreography_ref,
            entry_count=len(entries),
            head_hash=verification.head_hash,
            entries=entries,
            export_digest=export_digest,
        )

    def audit_repository(
        self,
        *,
        card_id: str,
        use_case_id: str,
        feature_set_id: str,
        feature_id: str,
        choreography_ref: str,
        actor_role: str,
        default_rto_seconds: int = 900,
        max_workers: int = 4,
    ) -> ContinuityAuditSummary:
        """Audit all alert-backed failure modes in the repository concurrently & idempotently."""
        candidates = self.evidence_repo.discover_failure_modes()
        requests = [
            FailureModeReviewRequest(
                card_id=card_id,
                use_case_id=use_case_id,
                feature_set_id=feature_set_id,
                feature_id=feature_id,
                failure_mode_id=item["failure_mode_id"],
                choreography_ref=choreography_ref,
                detection_ref=item["detection_ref"],
                detection_signal=item["detection_signal"],
                recovery_ref=item["recovery_ref"],
                rto_seconds=default_rto_seconds,
                actor_role=actor_role,
                idempotency_key=f"{card_id}:continuity:{item['failure_mode_id']}",
            )
            for item in candidates
        ]
        recorded = 0
        replayed = 0
        gaps: list[ArchitectureGapReport] = []

        def _run_one(req: FailureModeReviewRequest) -> tuple[str, ArchitectureGapReport | None]:
            try:
                outcome = self.process_review(req)
                return ("replayed" if outcome.replayed else "recorded", None)
            except ArchitectureGapError as exc:
                return ("gap", exc.report)

        with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
            for status, gap_report in pool.map(_run_one, requests):
                if status == "recorded":
                    recorded += 1
                elif status == "replayed":
                    replayed += 1
                elif gap_report is not None:
                    gaps.append(gap_report)

        verification = self.verify_audit_chain()
        return ContinuityAuditSummary(
            choreography_ref=choreography_ref,
            recorded_count=recorded,
            replayed_count=replayed,
            gap_reports=tuple(gaps),
            chain_verification=verification,
        )
