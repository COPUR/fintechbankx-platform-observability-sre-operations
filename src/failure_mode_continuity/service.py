"""Application service for idempotent failure-mode continuity reviews (FP1 & FP2)."""
from __future__ import annotations

from failure_mode_continuity.domain import (
    GENESIS_HASH,
    ArchitectureGapError,
    ArchitectureGapIssue,
    ArchitectureGapReport,
    AuditChainVerification,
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
        """FP1: Idempotently validate and atomically record a failure-mode continuity review."""
        digest = request.payload_digest()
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

        assert_valid_transition(state, ReviewState.VALIDATED)
        state = ReviewState.VALIDATED
        assert_valid_transition(state, ReviewState.RECORDED)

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
        self.audit_store.commit_atomic(request.idempotency_key, digest, record, entry)
        return IdempotentReviewOutcome(record=record, audit_entry=entry, replayed=False)

    def verify_audit_chain(self) -> AuditChainVerification:
        """Verify monotonic sequence, previous_hash linkage, and SHA-256 entry hashes."""
        entries = self.audit_store.list_audit_entries()
        errors: list[str] = []
        expected_prev = GENESIS_HASH
        for expected_seq, entry in enumerate(entries, start=1):
            if entry.sequence != expected_seq:
                errors.append(f"sequence gap at index {expected_seq}: found {entry.sequence}")
            if entry.previous_hash != expected_prev:
                errors.append(
                    f"broken previous_hash at sequence {entry.sequence}: "
                    f"expected {expected_prev}, found {entry.previous_hash}"
                )
            recomputed = entry.expected_hash()
            if entry.entry_hash != recomputed:
                errors.append(
                    f"tampered entry_hash at sequence {entry.sequence}: "
                    f"expected {recomputed}, found {entry.entry_hash}"
                )
            expected_prev = entry.entry_hash
        return AuditChainVerification(
            valid=len(errors) == 0,
            entry_count=len(entries),
            head_hash=expected_prev,
            errors=tuple(errors),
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
    ) -> ContinuityAuditSummary:
        """Audit all alert-backed failure modes in the repository idempotently."""
        candidates = self.evidence_repo.discover_failure_modes()
        recorded = 0
        replayed = 0
        gaps: list[ArchitectureGapReport] = []

        for item in candidates:
            req = FailureModeReviewRequest(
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
            try:
                outcome = self.process_review(req)
                if outcome.replayed:
                    replayed += 1
                else:
                    recorded += 1
            except ArchitectureGapError as exc:
                gaps.append(exc.report)

        verification = self.verify_audit_chain()
        return ContinuityAuditSummary(
            choreography_ref=choreography_ref,
            recorded_count=recorded,
            replayed_count=replayed,
            gap_reports=tuple(gaps),
            chain_verification=verification,
        )
