"""Application service for service SLO ownership and recovery documentation input validation."""
from __future__ import annotations

from service_slo_ownership.domain import (
    GENESIS_HASH,
    AuditChainVerification,
    InputValidationError,
    OwnershipAuditEntry,
    OwnershipRegistrationOutcome,
    OwnershipReviewState,
    RepositoryValidationSummary,
    ServiceSloOwnershipRecord,
    ServiceSloOwnershipRequest,
    ValidationIssue,
    ValidationReport,
    assert_valid_transition,
    is_safe_repo_relative_path,
    is_valid_namespace,
    is_valid_objective_target,
    is_valid_owner_role,
    is_valid_service_id,
    is_valid_slo_name,
    is_valid_window_days,
)
from service_slo_ownership.ports import (
    ClockPort,
    OwnershipAuditStorePort,
    SloEvidencePort,
)


class ServiceSloOwnershipService:
    """Orchestrates fail-closed input validation and atomic hash-chained audit recording."""

    def __init__(
        self,
        *,
        evidence_repo: SloEvidencePort,
        audit_store: OwnershipAuditStorePort,
        clock: ClockPort,
        strict_anonymity: bool = True,
    ) -> None:
        self.evidence_repo = evidence_repo
        self.audit_store = audit_store
        self.clock = clock
        self.strict_anonymity = strict_anonymity

    def validate_input(self, request: ServiceSloOwnershipRequest) -> ValidationReport:
        """Validate all service SLO ownership & recovery fields with zero state writes."""
        issues: list[ValidationIssue] = []

        if not request.card_id.strip():
            issues.append(ValidationIssue("MISSING_CARD_ID", "card_id", "card_id is required"))
        if not request.use_case_id.strip():
            issues.append(
                ValidationIssue("MISSING_USE_CASE_ID", "use_case_id", "use_case_id is required")
            )
        if not request.feature_set_id.strip():
            issues.append(
                ValidationIssue(
                    "MISSING_FEATURE_SET_ID", "feature_set_id", "feature_set_id is required"
                )
            )
        if not request.feature_id.strip():
            issues.append(
                ValidationIssue("MISSING_FEATURE_ID", "feature_id", "feature_id is required")
            )

        if not is_valid_service_id(request.service_id):
            issues.append(
                ValidationIssue(
                    "INVALID_SERVICE_ID",
                    "service_id",
                    f"service_id '{request.service_id}' must match svc-<domain>-<name>",
                )
            )
        if not is_valid_namespace(request.namespace):
            issues.append(
                ValidationIssue(
                    "INVALID_NAMESPACE",
                    "namespace",
                    f"namespace '{request.namespace}' must be a lowercase DNS label",
                )
            )
        if self.strict_anonymity and not is_valid_owner_role(request.owner_role):
            issues.append(
                ValidationIssue(
                    "ANONYMITY_VIOLATION",
                    "owner_role",
                    "owner_role must be a canonical role/squad identifier without personal identity",
                )
            )
        if self.strict_anonymity and not is_valid_owner_role(request.actor_role):
            issues.append(
                ValidationIssue(
                    "ANONYMITY_VIOLATION",
                    "actor_role",
                    "actor_role must be a canonical role identifier without personal identity",
                )
            )
        if not is_valid_slo_name(request.slo_name):
            issues.append(
                ValidationIssue(
                    "INVALID_SLO_NAME",
                    "slo_name",
                    f"slo_name '{request.slo_name}' must be a lowercase slug",
                )
            )
        if not is_valid_objective_target(request.objective_pct):
            issues.append(
                ValidationIssue(
                    "INVALID_OBJECTIVE_TARGET",
                    "objective_pct",
                    "objective_pct must be a finite number strictly in (0, 100]",
                )
            )
        if not is_valid_window_days(request.window_days):
            issues.append(
                ValidationIssue(
                    "INVALID_WINDOW_DAYS",
                    "window_days",
                    "window_days must be an integer in [1, 365]",
                )
            )

        choreography = request.choreography_ref.strip()
        if not choreography:
            issues.append(
                ValidationIssue(
                    "MISSING_CHOREOGRAPHY_REF", "choreography_ref", "choreography_ref is required"
                )
            )
        elif not is_safe_repo_relative_path(choreography):
            issues.append(
                ValidationIssue(
                    "INVALID_PATH",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' must be repo-relative",
                )
            )
        elif not self.evidence_repo.artifact_exists(choreography):
            issues.append(
                ValidationIssue(
                    "CHOREOGRAPHY_REF_NOT_FOUND",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' does not exist",
                )
            )

        slo_spec = request.slo_spec_ref.strip()
        if not slo_spec:
            issues.append(
                ValidationIssue("MISSING_SLO_SPEC", "slo_spec_ref", "slo_spec_ref is required")
            )
        elif not is_safe_repo_relative_path(slo_spec):
            issues.append(
                ValidationIssue(
                    "INVALID_PATH", "slo_spec_ref", f"slo_spec_ref '{slo_spec}' is invalid"
                )
            )
        elif not self.evidence_repo.artifact_exists(slo_spec):
            issues.append(
                ValidationIssue(
                    "SLO_SPEC_NOT_FOUND",
                    "slo_spec_ref",
                    f"SLO specification '{slo_spec}' does not exist",
                )
            )
        elif not self.evidence_repo.slo_spec_matches(
            slo_spec,
            service_id=request.service_id,
            owner_role=request.owner_role,
            slo_name=request.slo_name,
        ):
            issues.append(
                ValidationIssue(
                    "SLO_SPEC_MISMATCH",
                    "slo_spec_ref",
                    f"SLO specification '{slo_spec}' does not match service/owner/slo_name",
                )
            )

        runbook = request.recovery_runbook_ref.strip()
        if not runbook:
            issues.append(
                ValidationIssue(
                    "MISSING_RECOVERY_RUNBOOK",
                    "recovery_runbook_ref",
                    "recovery_runbook_ref is required",
                )
            )
        elif not is_safe_repo_relative_path(runbook):
            issues.append(
                ValidationIssue(
                    "INVALID_PATH",
                    "recovery_runbook_ref",
                    f"recovery_runbook_ref '{runbook}' is invalid",
                )
            )
        elif not self.evidence_repo.artifact_exists(runbook):
            issues.append(
                ValidationIssue(
                    "RECOVERY_RUNBOOK_NOT_FOUND",
                    "recovery_runbook_ref",
                    f"recovery runbook '{runbook}' does not exist",
                )
            )
        elif not self.evidence_repo.runbook_has_recovery_sections(runbook):
            issues.append(
                ValidationIssue(
                    "INCOMPLETE_RECOVERY_RUNBOOK",
                    "recovery_runbook_ref",
                    f"recovery runbook '{runbook}' must include Diagnose, Mitigate, and Escalate sections",
                )
            )

        return ValidationReport(
            card_id=request.card_id,
            service_id=request.service_id,
            slo_name=request.slo_name,
            slo_spec_ref=request.slo_spec_ref,
            recovery_runbook_ref=request.recovery_runbook_ref,
            issues=tuple(issues),
        )

    def register_slo_ownership(
        self, request: ServiceSloOwnershipRequest
    ) -> OwnershipRegistrationOutcome:
        """Fail-closed validate and atomically record a service SLO ownership entry."""
        state = OwnershipReviewState.DRAFT
        report = self.validate_input(request)
        if not report.valid:
            assert_valid_transition(state, OwnershipReviewState.REJECTED)
            raise InputValidationError(report)

        assert_valid_transition(state, OwnershipReviewState.VALIDATED)
        state = OwnershipReviewState.VALIDATED

        timestamp_utc = self.clock.now_utc_iso()
        sequence = self.audit_store.next_sequence()
        previous_hash = self.audit_store.head_hash()

        assert_valid_transition(state, OwnershipReviewState.RECORDED)
        record = ServiceSloOwnershipRecord(
            card_id=request.card_id,
            use_case_id=request.use_case_id,
            feature_set_id=request.feature_set_id,
            feature_id=request.feature_id,
            service_id=request.service_id,
            namespace=request.namespace,
            owner_role=request.owner_role,
            slo_name=request.slo_name,
            objective_pct=float(request.objective_pct),
            window_days=request.window_days,
            choreography_ref=request.choreography_ref,
            slo_spec_ref=request.slo_spec_ref,
            recovery_runbook_ref=request.recovery_runbook_ref,
            state=OwnershipReviewState.RECORDED,
            recorded_at_utc=timestamp_utc,
        )
        entry_hash = OwnershipAuditEntry.compute_entry_hash(
            sequence=sequence,
            previous_hash=previous_hash,
            timestamp_utc=timestamp_utc,
            card_id=request.card_id,
            service_id=request.service_id,
            owner_role=request.owner_role,
            slo_name=request.slo_name,
            from_state=OwnershipReviewState.VALIDATED,
            to_state=OwnershipReviewState.RECORDED,
            slo_spec_ref=request.slo_spec_ref,
            recovery_runbook_ref=request.recovery_runbook_ref,
            actor_role=request.actor_role,
        )
        entry = OwnershipAuditEntry(
            sequence=sequence,
            previous_hash=previous_hash,
            timestamp_utc=timestamp_utc,
            card_id=request.card_id,
            service_id=request.service_id,
            owner_role=request.owner_role,
            slo_name=request.slo_name,
            from_state=OwnershipReviewState.VALIDATED,
            to_state=OwnershipReviewState.RECORDED,
            slo_spec_ref=request.slo_spec_ref,
            recovery_runbook_ref=request.recovery_runbook_ref,
            actor_role=request.actor_role,
            entry_hash=entry_hash,
        )
        self.audit_store.commit_atomic(record, entry)
        return OwnershipRegistrationOutcome(record=record, audit_entry=entry)

    def verify_audit_chain(self) -> AuditChainVerification:
        """Verify SHA-256 hash chain continuity and monotonic sequence numbers."""
        entries = self.audit_store.list_audit_entries()
        errors: list[str] = []
        expected_prev = GENESIS_HASH
        for idx, entry in enumerate(entries, start=1):
            if entry.sequence != idx:
                errors.append(f"sequence gap at index {idx}: got {entry.sequence}")
            if entry.previous_hash != expected_prev:
                errors.append(
                    f"broken previous_hash at sequence {entry.sequence}: "
                    f"expected {expected_prev}, got {entry.previous_hash}"
                )
            recomputed = OwnershipAuditEntry.compute_entry_hash(
                sequence=entry.sequence,
                previous_hash=entry.previous_hash,
                timestamp_utc=entry.timestamp_utc,
                card_id=entry.card_id,
                service_id=entry.service_id,
                owner_role=entry.owner_role,
                slo_name=entry.slo_name,
                from_state=entry.from_state,
                to_state=entry.to_state,
                slo_spec_ref=entry.slo_spec_ref,
                recovery_runbook_ref=entry.recovery_runbook_ref,
                actor_role=entry.actor_role,
            )
            if recomputed != entry.entry_hash:
                errors.append(f"tampered entry_hash at sequence {entry.sequence}")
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
        window_days: int = 30,
    ) -> RepositoryValidationSummary:
        """Discover and validate every service SLO specification and recovery runbook."""
        discovered = self.evidence_repo.discover_service_slos()
        validated_count = 0
        failed_reports: list[ValidationReport] = []

        for item in discovered:
            req = ServiceSloOwnershipRequest(
                card_id=card_id,
                use_case_id=use_case_id,
                feature_set_id=feature_set_id,
                feature_id=feature_id,
                service_id=item["service_id"],
                namespace=item["namespace"],
                owner_role=item["owner_role"],
                slo_name=item["slo_name"],
                objective_pct=float(item["objective_pct"]),
                window_days=window_days,
                choreography_ref=choreography_ref,
                slo_spec_ref=item["slo_spec_ref"],
                recovery_runbook_ref=item["recovery_runbook_ref"],
                actor_role=actor_role,
            )
            try:
                self.register_slo_ownership(req)
                validated_count += 1
            except InputValidationError as exc:
                failed_reports.append(exc.report)

        verification = self.verify_audit_chain()
        return RepositoryValidationSummary(
            validated_count=validated_count,
            failed_reports=tuple(failed_reports),
            chain_verification=verification,
        )
