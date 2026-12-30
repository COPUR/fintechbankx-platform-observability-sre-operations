"""Application service for FP1 (record evidence) and FP2 (report missing evidence)."""
from __future__ import annotations

from typing import Any

from observability_traceability.domain import (
    GENESIS_HASH,
    MAX_IDEMPOTENCY_KEY_LENGTH,
    MAX_IDENTIFIER_LENGTH,
    MAX_INDICATOR_LENGTH,
    MAX_PATH_LENGTH,
    AuditChainVerification,
    AuditEntry,
    IncompleteRequirementReport,
    RepositoryAuditSummary,
    RequirementTrace,
    TraceabilityConflictError,
    TraceabilityOutcome,
    TraceabilityRequest,
    TraceabilityState,
    TraceabilityValidationError,
    ValidationIssue,
    assert_valid_transition,
    has_control_characters,
    is_safe_repo_relative_path,
    is_valid_actor_role,
    parse_traceability_request,
)
from observability_traceability.ports import (
    AuditStorePort,
    ClockPort,
    EvidenceRepositoryPort,
)


class ObservabilityTraceabilityService:
    """Coordinates fail-closed validation, atomic recording, and audit-chain verification."""

    def __init__(
        self,
        *,
        evidence_repo: EvidenceRepositoryPort,
        audit_store: AuditStorePort,
        clock: ClockPort,
        strict_anonymity: bool = True,
    ) -> None:
        self.evidence_repo = evidence_repo
        self.audit_store = audit_store
        self.clock = clock
        self.strict_anonymity = strict_anonymity

    def _safe_str(
        self,
        field_name: str,
        value: Any,
        *,
        max_length: int,
        issues: list[ValidationIssue],
    ) -> str:
        if not isinstance(value, str):
            issues.append(
                ValidationIssue("INVALID_FIELD_TYPE", field_name, f"{field_name} must be a string")
            )
            return ""
        if has_control_characters(value):
            issues.append(
                ValidationIssue(
                    "CONTROL_CHARACTER_FORBIDDEN",
                    field_name,
                    f"{field_name} must not contain control characters",
                )
            )
        if len(value) > max_length:
            issues.append(
                ValidationIssue(
                    "FIELD_TOO_LONG",
                    field_name,
                    f"{field_name} exceeds maximum length of {max_length}",
                )
            )
        return value

    def validate_request(self, request: TraceabilityRequest) -> IncompleteRequirementReport:
        """FP2: Validate request against repository evidence with zero state writes (0 W)."""
        issues: list[ValidationIssue] = []

        card_id = self._safe_str(
            "card_id", request.card_id, max_length=MAX_IDENTIFIER_LENGTH, issues=issues
        )
        use_case_id = self._safe_str(
            "use_case_id", request.use_case_id, max_length=MAX_IDENTIFIER_LENGTH, issues=issues
        )
        feature_set_id = self._safe_str(
            "feature_set_id",
            request.feature_set_id,
            max_length=MAX_IDENTIFIER_LENGTH,
            issues=issues,
        )
        feature_id = self._safe_str(
            "feature_id", request.feature_id, max_length=MAX_IDENTIFIER_LENGTH, issues=issues
        )
        requirement_id = self._safe_str(
            "requirement_id",
            request.requirement_id,
            max_length=MAX_IDENTIFIER_LENGTH,
            issues=issues,
        )
        idempotency_key = self._safe_str(
            "idempotency_key",
            request.idempotency_key,
            max_length=MAX_IDEMPOTENCY_KEY_LENGTH,
            issues=issues,
        )
        actor_role = self._safe_str(
            "actor_role", request.actor_role, max_length=MAX_IDENTIFIER_LENGTH, issues=issues
        )
        choreography_raw = self._safe_str(
            "choreography_ref",
            request.choreography_ref,
            max_length=MAX_PATH_LENGTH,
            issues=issues,
        )
        source_raw = self._safe_str(
            "source", request.source, max_length=MAX_PATH_LENGTH, issues=issues
        )
        indicator_raw = self._safe_str(
            "indicator", request.indicator, max_length=MAX_INDICATOR_LENGTH, issues=issues
        )

        if isinstance(request.card_id, str) and not card_id.strip():
            issues.append(ValidationIssue("MISSING_CARD_ID", "card_id", "card_id is required"))
        if isinstance(request.use_case_id, str) and not use_case_id.strip():
            issues.append(
                ValidationIssue("MISSING_USE_CASE_ID", "use_case_id", "use_case_id is required")
            )
        if isinstance(request.feature_set_id, str) and not feature_set_id.strip():
            issues.append(
                ValidationIssue(
                    "MISSING_FEATURE_SET_ID", "feature_set_id", "feature_set_id is required"
                )
            )
        if isinstance(request.feature_id, str) and not feature_id.strip():
            issues.append(
                ValidationIssue("MISSING_FEATURE_ID", "feature_id", "feature_id is required")
            )
        if isinstance(request.requirement_id, str) and not requirement_id.strip():
            issues.append(
                ValidationIssue(
                    "MISSING_REQUIREMENT_ID", "requirement_id", "requirement_id is required"
                )
            )
        if isinstance(request.idempotency_key, str) and not idempotency_key.strip():
            issues.append(
                ValidationIssue(
                    "MISSING_IDEMPOTENCY_KEY", "idempotency_key", "idempotency_key is required"
                )
            )

        if self.strict_anonymity and isinstance(request.actor_role, str) and not is_valid_actor_role(actor_role):
            issues.append(
                ValidationIssue(
                    "ANONYMITY_VIOLATION",
                    "actor_role",
                    "actor_role must be a canonical role identifier without personal identity",
                )
            )

        choreography = choreography_raw.strip()
        if isinstance(request.choreography_ref, str) and not choreography:
            issues.append(
                ValidationIssue(
                    "MISSING_CHOREOGRAPHY_REF",
                    "choreography_ref",
                    "choreography_ref is required",
                )
            )
        elif choreography and not is_safe_repo_relative_path(choreography):
            issues.append(
                ValidationIssue(
                    "INVALID_PATH",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' must be a safe repo-relative path",
                )
            )
        elif choreography and not self.evidence_repo.artifact_exists(choreography):
            issues.append(
                ValidationIssue(
                    "CHOREOGRAPHY_REF_NOT_FOUND",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' does not exist in repository",
                )
            )

        source = source_raw.strip()
        source_valid = False
        if isinstance(request.source, str) and not source:
            issues.append(
                ValidationIssue("MISSING_SOURCE", "source", "observability source is required")
            )
        elif source and not is_safe_repo_relative_path(source):
            issues.append(
                ValidationIssue(
                    "INVALID_PATH",
                    "source",
                    f"source '{source}' must be a safe repo-relative path",
                )
            )
        elif source and not self.evidence_repo.artifact_exists(source):
            issues.append(
                ValidationIssue(
                    "SOURCE_NOT_FOUND",
                    "source",
                    f"source artifact '{source}' does not exist in repository",
                )
            )
        elif source:
            source_valid = True

        indicator = indicator_raw.strip()
        if isinstance(request.indicator, str) and not indicator:
            issues.append(
                ValidationIssue(
                    "MISSING_INDICATOR", "indicator", "observability indicator is required"
                )
            )
        elif indicator and source_valid and not self.evidence_repo.indicator_exists(source, indicator):
            issues.append(
                ValidationIssue(
                    "INDICATOR_NOT_FOUND_IN_SOURCE",
                    "indicator",
                    f"indicator '{indicator}' was not found in '{source}'",
                )
            )

        if request.runbook_ref is not None:
            runbook_raw = self._safe_str(
                "runbook_ref", request.runbook_ref, max_length=MAX_PATH_LENGTH, issues=issues
            )
            if isinstance(request.runbook_ref, str):
                runbook = runbook_raw.strip()
                if not is_safe_repo_relative_path(runbook):
                    issues.append(
                        ValidationIssue(
                            "INVALID_PATH",
                            "runbook_ref",
                            f"runbook_ref '{runbook}' must be a safe repo-relative path",
                        )
                    )
                elif not self.evidence_repo.artifact_exists(runbook):
                    issues.append(
                        ValidationIssue(
                            "RUNBOOK_NOT_FOUND",
                            "runbook_ref",
                            f"runbook '{runbook}' does not exist in repository",
                        )
                    )

        return IncompleteRequirementReport(
            card_id=card_id,
            requirement_id=requirement_id,
            source=source_raw,
            indicator=indicator_raw,
            issues=tuple(issues),
        )

    def validate_raw_request_payload(self, payload: Any) -> IncompleteRequirementReport:
        """FP2: Strictly parse raw input and verify repository evidence with zero state writes."""
        request = parse_traceability_request(
            payload, strict_anonymity=self.strict_anonymity
        )
        return self.validate_request(request)

    def process_raw_request_payload(self, payload: Any) -> TraceabilityOutcome:
        """FP1: Strictly parse raw input fail-closed before idempotent atomic recording."""
        request = parse_traceability_request(
            payload, strict_anonymity=self.strict_anonymity
        )
        return self.process_request(request)

    def process_request(self, request: TraceabilityRequest) -> TraceabilityOutcome:
        """FP1: Validate and atomically record an observability requirement trace + audit entry."""
        digest = request.payload_digest()
        existing = self.audit_store.get_by_idempotency_key(request.idempotency_key)
        if existing is not None:
            existing_digest, existing_outcome = existing
            if existing_digest != digest:
                raise TraceabilityConflictError(
                    f"Idempotency key '{request.idempotency_key}' already committed with different payload"
                )
            return TraceabilityOutcome(
                trace=existing_outcome.trace,
                audit_entry=existing_outcome.audit_entry,
                replayed=True,
            )

        state = TraceabilityState.DRAFT
        report = self.validate_request(request)
        if not report.complete:
            assert_valid_transition(state, TraceabilityState.REJECTED)
            raise TraceabilityValidationError(report)

        assert_valid_transition(state, TraceabilityState.VALIDATED)
        state = TraceabilityState.VALIDATED
        assert_valid_transition(state, TraceabilityState.RECORDED)

        timestamp_utc = self.clock.now_utc_iso()
        sequence = self.audit_store.next_sequence()
        previous_hash = self.audit_store.head_hash()
        entry_hash = AuditEntry.compute_hash(
            sequence=sequence,
            previous_hash=previous_hash,
            timestamp_utc=timestamp_utc,
            card_id=request.card_id,
            requirement_id=request.requirement_id,
            from_state=state,
            to_state=TraceabilityState.RECORDED,
            choreography_ref=request.choreography_ref,
            source=request.source,
            indicator=request.indicator,
            actor_role=request.actor_role,
            idempotency_key=request.idempotency_key,
        )
        trace = RequirementTrace(
            card_id=request.card_id,
            use_case_id=request.use_case_id,
            feature_set_id=request.feature_set_id,
            feature_id=request.feature_id,
            requirement_id=request.requirement_id,
            choreography_ref=request.choreography_ref,
            source=request.source,
            indicator=request.indicator,
            runbook_ref=request.runbook_ref,
            state=TraceabilityState.RECORDED,
            recorded_at_utc=timestamp_utc,
        )
        entry = AuditEntry(
            sequence=sequence,
            previous_hash=previous_hash,
            timestamp_utc=timestamp_utc,
            card_id=request.card_id,
            requirement_id=request.requirement_id,
            from_state=state,
            to_state=TraceabilityState.RECORDED,
            choreography_ref=request.choreography_ref,
            source=request.source,
            indicator=request.indicator,
            actor_role=request.actor_role,
            idempotency_key=request.idempotency_key,
            entry_hash=entry_hash,
        )
        self.audit_store.commit_atomic(request.idempotency_key, digest, trace, entry)
        return TraceabilityOutcome(trace=trace, audit_entry=entry, replayed=False)

    def verify_audit_chain(self) -> AuditChainVerification:
        """Verify monotonic sequence, previous_hash linkage, and SHA-256 integrity."""
        entries = self.audit_store.list_audit_entries()
        errors: list[str] = []
        expected_prev = GENESIS_HASH
        for expected_seq, entry in enumerate(entries, start=1):
            if entry.sequence != expected_seq:
                errors.append(
                    f"sequence gap at index {expected_seq}: found {entry.sequence}"
                )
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
    ) -> RepositoryAuditSummary:
        """Audit all discovered repository observability requirements and record valid traces."""
        candidates = self.evidence_repo.discover_requirements()
        recorded = 0
        incomplete: list[IncompleteRequirementReport] = []

        for idx, item in enumerate(candidates, start=1):
            req = TraceabilityRequest(
                card_id=card_id,
                use_case_id=use_case_id,
                feature_set_id=feature_set_id,
                feature_id=feature_id,
                requirement_id=str(item["requirement_id"] or ""),
                choreography_ref=choreography_ref,
                source=str(item["source"] or ""),
                indicator=str(item["indicator"] or ""),
                runbook_ref=item["runbook_ref"],
                actor_role=actor_role,
                idempotency_key=f"{card_id}:audit:{idx}:{item['requirement_id']}",
            )
            try:
                self.process_request(req)
                recorded += 1
            except TraceabilityValidationError as exc:
                incomplete.append(exc.report)

        verification = self.verify_audit_chain()
        return RepositoryAuditSummary(
            choreography_ref=choreography_ref,
            recorded_count=recorded,
            incomplete_reports=tuple(incomplete),
            chain_verification=verification,
        )
