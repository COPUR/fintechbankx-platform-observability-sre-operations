"""Application service for service SLO ownership and recovery documentation audit trail."""
from __future__ import annotations

from service_slo_ownership.domain import (
    GENESIS_HASH,
    AuditTrailVerification,
    OwnershipAuditOutcome,
    OwnershipAuditState,
    SloOwnershipAuditEntry,
    SloOwnershipRecord,
    SloOwnershipRequest,
    SloOwnershipSummary,
    SloOwnershipValidationError,
    SloValidationIssue,
    SloValidationReport,
    assert_valid_transition,
    is_safe_repo_relative_path,
    is_valid_role,
)
from service_slo_ownership.ports import (
    ClockPort,
    SloEvidencePort,
    SloOwnershipAuditStorePort,
)


class ServiceSloOwnershipService:
    """Validates SLO ownership and recovery docs and maintains an immutable audit trail."""

    def __init__(
        self,
        *,
        evidence_repo: SloEvidencePort,
        audit_store: SloOwnershipAuditStorePort,
        clock: ClockPort,
        strict_anonymity: bool = True,
    ) -> None:
        self.evidence_repo = evidence_repo
        self.audit_store = audit_store
        self.clock = clock
        self.strict_anonymity = strict_anonymity

    def validate_request(self, request: SloOwnershipRequest) -> SloValidationReport:
        """Validate ownership, SLO spec, generated rule, and recovery doc with zero writes."""
        issues: list[SloValidationIssue] = []

        for field_name, value, code in (
            ("card_id", request.card_id, "MISSING_CARD_ID"),
            ("use_case_id", request.use_case_id, "MISSING_USE_CASE_ID"),
            ("feature_set_id", request.feature_set_id, "MISSING_FEATURE_SET_ID"),
            ("feature_id", request.feature_id, "MISSING_FEATURE_ID"),
            ("service_id", request.service_id, "MISSING_SERVICE_ID"),
            ("objective_name", request.objective_name, "MISSING_OBJECTIVE_NAME"),
            ("alert_name", request.alert_name, "MISSING_ALERT_NAME"),
            ("change_reason", request.change_reason, "MISSING_CHANGE_REASON"),
        ):
            if not value or not value.strip():
                issues.append(
                    SloValidationIssue(
                        code=code,
                        field=field_name,
                        message=f"Required field '{field_name}' must be non-empty",
                    )
                )

        if not (0.0 < request.objective_target < 100.0):
            issues.append(
                SloValidationIssue(
                    code="INVALID_OBJECTIVE_TARGET",
                    field="objective_target",
                    message="SLO objective_target must be strictly between 0 and 100",
                )
            )

        if self.strict_anonymity:
            if not is_valid_role(request.owner_role):
                issues.append(
                    SloValidationIssue(
                        code="ANONYMITY_VIOLATION",
                        field="owner_role",
                        message="owner_role must be a canonical role identifier (no PII)",
                    )
                )
            if not is_valid_role(request.actor_role):
                issues.append(
                    SloValidationIssue(
                        code="ANONYMITY_VIOLATION",
                        field="actor_role",
                        message="actor_role must be a canonical role identifier (no PII)",
                    )
                )

        # Choreography reference
        if not request.choreography_ref.strip():
            issues.append(
                SloValidationIssue(
                    code="MISSING_CHOREOGRAPHY_REF",
                    field="choreography_ref",
                    message="choreography_ref is required",
                )
            )
        elif not is_safe_repo_relative_path(request.choreography_ref):
            issues.append(
                SloValidationIssue(
                    code="INVALID_PATH",
                    field="choreography_ref",
                    message="choreography_ref must be a safe repo-relative path",
                )
            )
        elif not self.evidence_repo.artifact_exists(request.choreography_ref):
            issues.append(
                SloValidationIssue(
                    code="CHOREOGRAPHY_REF_NOT_FOUND",
                    field="choreography_ref",
                    message=f"Choreography reference not found: {request.choreography_ref}",
                )
            )

        # SLO spec reference
        if not request.slo_spec_ref.strip():
            issues.append(
                SloValidationIssue(
                    code="MISSING_SLO_SPEC",
                    field="slo_spec_ref",
                    message="slo_spec_ref is required",
                )
            )
        elif not is_safe_repo_relative_path(request.slo_spec_ref):
            issues.append(
                SloValidationIssue(
                    code="INVALID_PATH",
                    field="slo_spec_ref",
                    message="slo_spec_ref must be a safe repo-relative path",
                )
            )
        elif not self.evidence_repo.artifact_exists(request.slo_spec_ref):
            issues.append(
                SloValidationIssue(
                    code="SLO_SPEC_NOT_FOUND",
                    field="slo_spec_ref",
                    message=f"SLO spec not found: {request.slo_spec_ref}",
                )
            )

        # Generated Prometheus rule reference + alert presence
        if not request.generated_rule_ref.strip():
            issues.append(
                SloValidationIssue(
                    code="MISSING_GENERATED_RULE",
                    field="generated_rule_ref",
                    message="generated_rule_ref is required",
                )
            )
        elif not is_safe_repo_relative_path(request.generated_rule_ref):
            issues.append(
                SloValidationIssue(
                    code="INVALID_PATH",
                    field="generated_rule_ref",
                    message="generated_rule_ref must be a safe repo-relative path",
                )
            )
        elif not self.evidence_repo.artifact_exists(request.generated_rule_ref):
            issues.append(
                SloValidationIssue(
                    code="GENERATED_RULE_NOT_FOUND",
                    field="generated_rule_ref",
                    message=f"Generated SLO rule not found: {request.generated_rule_ref}",
                )
            )
        elif request.alert_name.strip() and not self.evidence_repo.alert_exists(
            request.generated_rule_ref, request.alert_name
        ):
            issues.append(
                SloValidationIssue(
                    code="ALERT_NOT_FOUND_IN_RULE",
                    field="alert_name",
                    message=f"Alert '{request.alert_name}' not found in {request.generated_rule_ref}",
                )
            )

        # Recovery documentation reference + required sections
        if not request.recovery_doc_ref.strip():
            issues.append(
                SloValidationIssue(
                    code="MISSING_RECOVERY_DOC",
                    field="recovery_doc_ref",
                    message="recovery_doc_ref is required",
                )
            )
        elif not is_safe_repo_relative_path(request.recovery_doc_ref):
            issues.append(
                SloValidationIssue(
                    code="INVALID_PATH",
                    field="recovery_doc_ref",
                    message="recovery_doc_ref must be a safe repo-relative path",
                )
            )
        elif not self.evidence_repo.artifact_exists(request.recovery_doc_ref):
            issues.append(
                SloValidationIssue(
                    code="RECOVERY_DOC_NOT_FOUND",
                    field="recovery_doc_ref",
                    message=f"Recovery runbook not found: {request.recovery_doc_ref}",
                )
            )
        elif not self.evidence_repo.recovery_doc_complete(request.recovery_doc_ref):
            issues.append(
                SloValidationIssue(
                    code="INCOMPLETE_RECOVERY_DOC",
                    field="recovery_doc_ref",
                    message=(
                        f"Recovery runbook '{request.recovery_doc_ref}' must contain "
                        "Diagnose, Mitigate, and Escalate sections"
                    ),
                )
            )

        return SloValidationReport(
            card_id=request.card_id,
            service_id=request.service_id,
            objective_name=request.objective_name,
            slo_spec_ref=request.slo_spec_ref,
            recovery_doc_ref=request.recovery_doc_ref,
            issues=tuple(issues),
        )

    def record_ownership(self, request: SloOwnershipRequest) -> OwnershipAuditOutcome:
        """Validate and atomically record an SLO ownership entry into the audit trail."""
        state = OwnershipAuditState.DRAFT
        report = self.validate_request(request)
        if not report.complete:
            assert_valid_transition(state, OwnershipAuditState.REJECTED)
            raise SloOwnershipValidationError(report)

        assert_valid_transition(state, OwnershipAuditState.VALIDATED)
        state = OwnershipAuditState.VALIDATED
        assert_valid_transition(state, OwnershipAuditState.RECORDED)

        timestamp = self.clock.now_utc_iso()
        sequence = self.audit_store.next_sequence()
        previous_hash = self.audit_store.head_hash()

        entry_hash = SloOwnershipAuditEntry.compute_hash(
            sequence=sequence,
            previous_hash=previous_hash,
            timestamp_utc=timestamp,
            card_id=request.card_id,
            service_id=request.service_id,
            objective_name=request.objective_name,
            objective_target=request.objective_target,
            owner_role=request.owner_role,
            from_state=OwnershipAuditState.VALIDATED,
            to_state=OwnershipAuditState.RECORDED,
            choreography_ref=request.choreography_ref,
            slo_spec_ref=request.slo_spec_ref,
            generated_rule_ref=request.generated_rule_ref,
            alert_name=request.alert_name,
            recovery_doc_ref=request.recovery_doc_ref,
            actor_role=request.actor_role,
            change_reason=request.change_reason,
        )

        record = SloOwnershipRecord(
            card_id=request.card_id,
            use_case_id=request.use_case_id,
            feature_set_id=request.feature_set_id,
            feature_id=request.feature_id,
            service_id=request.service_id,
            objective_name=request.objective_name,
            objective_target=request.objective_target,
            owner_role=request.owner_role,
            choreography_ref=request.choreography_ref,
            slo_spec_ref=request.slo_spec_ref,
            generated_rule_ref=request.generated_rule_ref,
            alert_name=request.alert_name,
            recovery_doc_ref=request.recovery_doc_ref,
            state=OwnershipAuditState.RECORDED,
            recorded_at_utc=timestamp,
        )
        audit_entry = SloOwnershipAuditEntry(
            sequence=sequence,
            previous_hash=previous_hash,
            timestamp_utc=timestamp,
            card_id=request.card_id,
            service_id=request.service_id,
            objective_name=request.objective_name,
            objective_target=request.objective_target,
            owner_role=request.owner_role,
            from_state=OwnershipAuditState.VALIDATED,
            to_state=OwnershipAuditState.RECORDED,
            choreography_ref=request.choreography_ref,
            slo_spec_ref=request.slo_spec_ref,
            generated_rule_ref=request.generated_rule_ref,
            alert_name=request.alert_name,
            recovery_doc_ref=request.recovery_doc_ref,
            actor_role=request.actor_role,
            change_reason=request.change_reason,
            entry_hash=entry_hash,
        )
        self.audit_store.append_atomic(record, audit_entry)
        return OwnershipAuditOutcome(record=record, audit_entry=audit_entry)

    def verify_audit_trail(self) -> AuditTrailVerification:
        """Verify monotonic sequence, previous_hash linkage, and SHA-256 entry hashes."""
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
            recomputed = entry.expected_hash()
            if entry.entry_hash != recomputed:
                errors.append(
                    f"tampered entry_hash at sequence {entry.sequence}: "
                    f"expected {recomputed}, got {entry.entry_hash}"
                )
            expected_prev = entry.entry_hash

        head = entries[-1].entry_hash if entries else GENESIS_HASH
        return AuditTrailVerification(
            valid=len(errors) == 0,
            entry_count=len(entries),
            head_hash=head,
            errors=tuple(errors),
        )

    def query_audit_trail(
        self,
        *,
        service_id: str | None = None,
        owner_role: str | None = None,
    ) -> tuple[SloOwnershipAuditEntry, ...]:
        """Query immutable audit trail entries filtered by service_id and/or owner_role."""
        entries = self.audit_store.list_audit_entries()
        matched = [
            entry
            for entry in entries
            if (service_id is None or entry.service_id == service_id)
            and (owner_role is None or entry.owner_role == owner_role)
        ]
        return tuple(matched)

    def audit_repository(
        self,
        *,
        card_id: str,
        use_case_id: str,
        feature_set_id: str,
        feature_id: str,
        choreography_ref: str,
        actor_role: str,
    ) -> SloOwnershipSummary:
        """Discover all repository SLO definitions and record them in the audit trail."""
        discovered = self.evidence_repo.discover_service_objectives()
        recorded_count = 0
        validation_reports: list[SloValidationReport] = []

        for item in discovered:
            req = SloOwnershipRequest(
                card_id=card_id,
                use_case_id=use_case_id,
                feature_set_id=feature_set_id,
                feature_id=feature_id,
                service_id=str(item["service_id"]),
                objective_name=str(item["objective_name"]),
                objective_target=float(item["objective_target"]),
                owner_role=str(item["owner_role"]),
                choreography_ref=choreography_ref,
                slo_spec_ref=str(item["slo_spec_ref"]),
                generated_rule_ref=str(item["generated_rule_ref"]),
                alert_name=str(item["alert_name"]),
                recovery_doc_ref=str(item["recovery_doc_ref"]),
                actor_role=actor_role,
                change_reason="repository-slo-ownership-audit",
            )
            try:
                self.record_ownership(req)
                recorded_count += 1
            except SloOwnershipValidationError as exc:
                validation_reports.append(exc.report)

        verification = self.verify_audit_trail()
        return SloOwnershipSummary(
            choreography_ref=choreography_ref,
            recorded_count=recorded_count,
            validation_reports=tuple(validation_reports),
            trail_verification=verification,
        )
