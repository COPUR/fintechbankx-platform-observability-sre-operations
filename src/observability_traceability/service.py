"""Application service for idempotent observability requirements traceability (FP1 & FP2)."""
from __future__ import annotations

from observability_traceability.domain import (
    GENESIS_HASH,
    AuditChainVerification,
    IdempotencyConflictError,
    IdempotentTraceabilityOutcome,
    TraceabilityAuditEntry,
    TraceabilityAuditSummary,
    TraceabilityGapError,
    TraceabilityGapIssue,
    TraceabilityGapReport,
    TraceabilityReviewRecord,
    TraceabilityReviewRequest,
    TraceabilityState,
    assert_valid_transition,
    is_safe_repo_relative_path,
    is_valid_actor_role,
)
from observability_traceability.ports import (
    ClockPort,
    IdempotentTraceabilityStorePort,
    TraceabilityEvidencePort,
)


class ObservabilityTraceabilityService:
    """Orchestrates fail-closed traceability gap checks, idempotent replay, and audit chaining."""

    def __init__(
        self,
        *,
        evidence_repo: TraceabilityEvidencePort,
        audit_store: IdempotentTraceabilityStorePort,
        clock: ClockPort,
        strict_anonymity: bool = True,
    ) -> None:
        self.evidence_repo = evidence_repo
        self.audit_store = audit_store
        self.clock = clock
        self.strict_anonymity = strict_anonymity

    def validate_traceability(
        self, request: TraceabilityReviewRequest
    ) -> TraceabilityGapReport:
        """FP2: Validate requirement, telemetry, and verification links with zero writes (0 W)."""
        issues: list[TraceabilityGapIssue] = []

        if not request.card_id.strip():
            issues.append(TraceabilityGapIssue("MISSING_CARD_ID", "card_id", "card_id is required"))
        if not request.use_case_id.strip():
            issues.append(
                TraceabilityGapIssue(
                    "MISSING_USE_CASE_ID", "use_case_id", "use_case_id is required"
                )
            )
        if not request.feature_set_id.strip():
            issues.append(
                TraceabilityGapIssue(
                    "MISSING_FEATURE_SET_ID", "feature_set_id", "feature_set_id is required"
                )
            )
        if not request.feature_id.strip():
            issues.append(
                TraceabilityGapIssue(
                    "MISSING_FEATURE_ID", "feature_id", "feature_id is required"
                )
            )
        if not request.requirement_id.strip():
            issues.append(
                TraceabilityGapIssue(
                    "MISSING_REQUIREMENT_ID", "requirement_id", "requirement_id is required"
                )
            )
        if not request.idempotency_key.strip():
            issues.append(
                TraceabilityGapIssue(
                    "MISSING_IDEMPOTENCY_KEY", "idempotency_key", "idempotency_key is required"
                )
            )
        if self.strict_anonymity and not is_valid_actor_role(request.actor_role):
            issues.append(
                TraceabilityGapIssue(
                    "ANONYMITY_VIOLATION",
                    "actor_role",
                    "actor_role must be a canonical role identifier without personal identity",
                )
            )

        choreography = request.choreography_ref.strip()
        if not choreography:
            issues.append(
                TraceabilityGapIssue(
                    "MISSING_CHOREOGRAPHY_REF", "choreography_ref", "choreography_ref is required"
                )
            )
        elif not is_safe_repo_relative_path(choreography):
            issues.append(
                TraceabilityGapIssue(
                    "INVALID_PATH",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' must be repo-relative",
                )
            )
        elif not self.evidence_repo.artifact_exists(choreography):
            issues.append(
                TraceabilityGapIssue(
                    "CHOREOGRAPHY_REF_NOT_FOUND",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' does not exist",
                )
            )

        requirement_ref = request.requirement_ref.strip()
        if not requirement_ref:
            issues.append(
                TraceabilityGapIssue(
                    "MISSING_REQUIREMENT_EVIDENCE",
                    "requirement_ref",
                    "requirement specification path is required",
                )
            )
        elif not is_safe_repo_relative_path(requirement_ref):
            issues.append(
                TraceabilityGapIssue(
                    "INVALID_PATH",
                    "requirement_ref",
                    f"requirement_ref '{requirement_ref}' is invalid",
                )
            )
        elif not self.evidence_repo.artifact_exists(requirement_ref):
            issues.append(
                TraceabilityGapIssue(
                    "REQUIREMENT_NOT_FOUND",
                    "requirement_ref",
                    f"requirement artifact '{requirement_ref}' does not exist",
                )
            )

        telemetry = request.telemetry_ref.strip()
        telemetry_valid = False
        if not telemetry:
            issues.append(
                TraceabilityGapIssue(
                    "MISSING_TELEMETRY_EVIDENCE",
                    "telemetry_ref",
                    "telemetry implementation path is required",
                )
            )
        elif not is_safe_repo_relative_path(telemetry):
            issues.append(
                TraceabilityGapIssue(
                    "INVALID_PATH", "telemetry_ref", f"telemetry_ref '{telemetry}' is invalid"
                )
            )
        elif not self.evidence_repo.artifact_exists(telemetry):
            issues.append(
                TraceabilityGapIssue(
                    "TELEMETRY_NOT_FOUND",
                    "telemetry_ref",
                    f"telemetry artifact '{telemetry}' does not exist",
                )
            )
        else:
            telemetry_valid = True

        signal = request.telemetry_signal.strip()
        if not signal:
            issues.append(
                TraceabilityGapIssue(
                    "MISSING_TELEMETRY_SIGNAL",
                    "telemetry_signal",
                    "telemetry_signal is required",
                )
            )
        elif telemetry_valid and not self.evidence_repo.signal_exists(telemetry, signal):
            issues.append(
                TraceabilityGapIssue(
                    "SIGNAL_NOT_FOUND_IN_TELEMETRY",
                    "telemetry_signal",
                    f"signal '{signal}' not found in '{telemetry}'",
                )
            )

        verification = request.verification_ref.strip()
        if not verification:
            issues.append(
                TraceabilityGapIssue(
                    "MISSING_VERIFICATION_EVIDENCE",
                    "verification_ref",
                    "verification evidence path (runbook or test) is required",
                )
            )
        elif not is_safe_repo_relative_path(verification):
            issues.append(
                TraceabilityGapIssue(
                    "INVALID_PATH",
                    "verification_ref",
                    f"verification_ref '{verification}' is invalid",
                )
            )
        elif not self.evidence_repo.artifact_exists(verification):
            issues.append(
                TraceabilityGapIssue(
                    "VERIFICATION_NOT_FOUND",
                    "verification_ref",
                    f"verification artifact '{verification}' does not exist",
                )
            )

        return TraceabilityGapReport(
            card_id=request.card_id,
            requirement_id=request.requirement_id,
            requirement_ref=request.requirement_ref,
            telemetry_ref=request.telemetry_ref,
            verification_ref=request.verification_ref,
            issues=tuple(issues),
        )

    def process_traceability(
        self, request: TraceabilityReviewRequest
    ) -> IdempotentTraceabilityOutcome:
        """FP1: Idempotently validate and atomically record an observability traceability link."""
        digest = request.payload_digest()
        existing = self.audit_store.get_by_idempotency_key(request.idempotency_key)
        if existing is not None:
            existing_digest, existing_outcome = existing
            if existing_digest != digest:
                raise IdempotencyConflictError(
                    f"Idempotency key '{request.idempotency_key}' already committed with different payload"
                )
            return IdempotentTraceabilityOutcome(
                record=existing_outcome.record,
                audit_entry=existing_outcome.audit_entry,
                replayed=True,
            )

        state = TraceabilityState.DRAFT
        report = self.validate_traceability(request)
        if not report.complete:
            assert_valid_transition(state, TraceabilityState.REJECTED)
            raise TraceabilityGapError(report)

        assert_valid_transition(state, TraceabilityState.VALIDATED)
        state = TraceabilityState.VALIDATED
        assert_valid_transition(state, TraceabilityState.RECORDED)

        timestamp_utc = self.clock.now_utc_iso()
        sequence = self.audit_store.next_sequence()
        previous_hash = self.audit_store.head_hash()
        entry_hash = TraceabilityAuditEntry.compute_hash(
            sequence=sequence,
            previous_hash=previous_hash,
            timestamp_utc=timestamp_utc,
            card_id=request.card_id,
            requirement_id=request.requirement_id,
            from_state=state,
            to_state=TraceabilityState.RECORDED,
            choreography_ref=request.choreography_ref,
            requirement_ref=request.requirement_ref,
            telemetry_ref=request.telemetry_ref,
            telemetry_signal=request.telemetry_signal,
            verification_ref=request.verification_ref,
            actor_role=request.actor_role,
            idempotency_key=request.idempotency_key,
        )
        record = TraceabilityReviewRecord(
            card_id=request.card_id,
            use_case_id=request.use_case_id,
            feature_set_id=request.feature_set_id,
            feature_id=request.feature_id,
            requirement_id=request.requirement_id,
            choreography_ref=request.choreography_ref,
            requirement_ref=request.requirement_ref,
            telemetry_ref=request.telemetry_ref,
            telemetry_signal=request.telemetry_signal,
            verification_ref=request.verification_ref,
            state=TraceabilityState.RECORDED,
            recorded_at_utc=timestamp_utc,
        )
        entry = TraceabilityAuditEntry(
            sequence=sequence,
            previous_hash=previous_hash,
            timestamp_utc=timestamp_utc,
            card_id=request.card_id,
            requirement_id=request.requirement_id,
            from_state=state,
            to_state=TraceabilityState.RECORDED,
            choreography_ref=request.choreography_ref,
            requirement_ref=request.requirement_ref,
            telemetry_ref=request.telemetry_ref,
            telemetry_signal=request.telemetry_signal,
            verification_ref=request.verification_ref,
            actor_role=request.actor_role,
            idempotency_key=request.idempotency_key,
            entry_hash=entry_hash,
        )
        self.audit_store.commit_atomic(request.idempotency_key, digest, record, entry)
        return IdempotentTraceabilityOutcome(record=record, audit_entry=entry, replayed=False)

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
    ) -> TraceabilityAuditSummary:
        """Audit all observability requirement traceability links in the repository idempotently."""
        candidates = self.evidence_repo.discover_requirements()
        recorded = 0
        replayed = 0
        gaps: list[TraceabilityGapReport] = []

        for item in candidates:
            req = TraceabilityReviewRequest(
                card_id=card_id,
                use_case_id=use_case_id,
                feature_set_id=feature_set_id,
                feature_id=feature_id,
                requirement_id=item["requirement_id"],
                choreography_ref=choreography_ref,
                requirement_ref=item["requirement_ref"],
                telemetry_ref=item["telemetry_ref"],
                telemetry_signal=item["telemetry_signal"],
                verification_ref=item["verification_ref"],
                actor_role=actor_role,
                idempotency_key=f"{card_id}:traceability:{item['requirement_id']}",
            )
            try:
                outcome = self.process_traceability(req)
                if outcome.replayed:
                    replayed += 1
                else:
                    recorded += 1
            except TraceabilityGapError as exc:
                gaps.append(exc.report)

        verification = self.verify_audit_chain()
        return TraceabilityAuditSummary(
            choreography_ref=choreography_ref,
            recorded_count=recorded,
            replayed_count=replayed,
            gap_reports=tuple(gaps),
            chain_verification=verification,
        )
