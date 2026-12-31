"""Application service for FP1 (record evidence) and FP2 (report missing evidence)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from observability_traceability.domain import (
    GENESIS_HASH,
    AuditChainVerification,
    AuditEntry,
    IncompleteRequirementReport,
    RepositoryAuditSummary,
    RequirementTrace,
    TraceabilityConcurrencyError,
    TraceabilityConflictError,
    TraceabilityOutcome,
    TraceabilityRequest,
    TraceabilityState,
    TraceabilityValidationError,
    ValidationIssue,
    assert_valid_transition,
    is_safe_repo_relative_path,
    is_valid_actor_role,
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

    def validate_request(self, request: TraceabilityRequest) -> IncompleteRequirementReport:
        """FP2: Validate request against repository evidence with zero state writes (0 W)."""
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
        if not request.requirement_id.strip():
            issues.append(
                ValidationIssue(
                    "MISSING_REQUIREMENT_ID", "requirement_id", "requirement_id is required"
                )
            )
        if not request.idempotency_key.strip():
            issues.append(
                ValidationIssue(
                    "MISSING_IDEMPOTENCY_KEY", "idempotency_key", "idempotency_key is required"
                )
            )
        if request.expected_version is not None and (
            isinstance(request.expected_version, bool)
            or not isinstance(request.expected_version, int)
            or request.expected_version < 0
        ):
            issues.append(
                ValidationIssue(
                    "INVALID_EXPECTED_VERSION",
                    "expected_version",
                    "expected_version must be a non-negative integer",
                )
            )

        if self.strict_anonymity and not is_valid_actor_role(request.actor_role):
            issues.append(
                ValidationIssue(
                    "ANONYMITY_VIOLATION",
                    "actor_role",
                    "actor_role must be a canonical role identifier without personal identity",
                )
            )

        choreography = request.choreography_ref.strip()
        if not choreography:
            issues.append(
                ValidationIssue(
                    "MISSING_CHOREOGRAPHY_REF",
                    "choreography_ref",
                    "choreography_ref is required",
                )
            )
        elif not is_safe_repo_relative_path(choreography):
            issues.append(
                ValidationIssue(
                    "INVALID_PATH",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' must be a safe repo-relative path",
                )
            )
        elif not self.evidence_repo.artifact_exists(choreography):
            issues.append(
                ValidationIssue(
                    "CHOREOGRAPHY_REF_NOT_FOUND",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' does not exist in repository",
                )
            )

        source = request.source.strip()
        source_valid = False
        if not source:
            issues.append(
                ValidationIssue("MISSING_SOURCE", "source", "observability source is required")
            )
        elif not is_safe_repo_relative_path(source):
            issues.append(
                ValidationIssue(
                    "INVALID_PATH",
                    "source",
                    f"source '{source}' must be a safe repo-relative path",
                )
            )
        elif not self.evidence_repo.artifact_exists(source):
            issues.append(
                ValidationIssue(
                    "SOURCE_NOT_FOUND",
                    "source",
                    f"source artifact '{source}' does not exist in repository",
                )
            )
        else:
            source_valid = True

        indicator = request.indicator.strip()
        if not indicator:
            issues.append(
                ValidationIssue(
                    "MISSING_INDICATOR", "indicator", "observability indicator is required"
                )
            )
        elif source_valid and not self.evidence_repo.indicator_exists(source, indicator):
            issues.append(
                ValidationIssue(
                    "INDICATOR_NOT_FOUND_IN_SOURCE",
                    "indicator",
                    f"indicator '{indicator}' was not found in '{source}'",
                )
            )

        if request.runbook_ref is not None:
            runbook = request.runbook_ref.strip()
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
            card_id=request.card_id,
            requirement_id=request.requirement_id,
            source=request.source,
            indicator=request.indicator,
            issues=tuple(issues),
        )

    def process_request(self, request: TraceabilityRequest) -> TraceabilityOutcome:
        """FP1: Concurrency-safe, optimistic-locked atomic recording of traceability + audit entry."""
        digest = request.payload_digest()
        with self.audit_store.lock():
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

            actual_version = self.audit_store.current_version(request.requirement_id)
            if (
                request.expected_version is not None
                and actual_version != request.expected_version
            ):
                raise TraceabilityConcurrencyError(
                    requirement_id=request.requirement_id,
                    expected_version=request.expected_version,
                    actual_version=actual_version,
                )

            assert_valid_transition(state, TraceabilityState.VALIDATED)
            state = TraceabilityState.VALIDATED
            assert_valid_transition(state, TraceabilityState.RECORDED)

            next_version = actual_version + 1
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
                version=next_version,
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
            self.audit_store.commit_atomic_cas(
                request.idempotency_key,
                digest,
                request.expected_version,
                trace,
                entry,
            )
            return TraceabilityOutcome(trace=trace, audit_entry=entry, replayed=False)

    def process_requests_concurrent(
        self,
        requests: list[TraceabilityRequest],
        *,
        max_workers: int = 4,
    ) -> list[TraceabilityOutcome]:
        """Process a batch of traceability requests concurrently with bounded worker threads."""
        if max_workers <= 0:
            raise ValueError("max_workers must be positive")
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            return list(pool.map(self.process_request, requests))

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
        max_workers: int = 4,
    ) -> RepositoryAuditSummary:
        """Audit all discovered repository observability requirements concurrently & idempotently."""
        candidates = self.evidence_repo.discover_requirements()
        requests = [
            TraceabilityRequest(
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
            for idx, item in enumerate(candidates, start=1)
        ]
        recorded = 0
        incomplete: list[IncompleteRequirementReport] = []

        def _run_one(req: TraceabilityRequest) -> tuple[bool, IncompleteRequirementReport | None]:
            try:
                self.process_request(req)
                return (True, None)
            except TraceabilityValidationError as exc:
                return (False, exc.report)

        with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
            for ok, report in pool.map(_run_one, requests):
                if ok:
                    recorded += 1
                elif report is not None:
                    incomplete.append(report)

        verification = self.verify_audit_chain()
        return RepositoryAuditSummary(
            choreography_ref=choreography_ref,
            recorded_count=recorded,
            incomplete_reports=tuple(incomplete),
            chain_verification=verification,
        )
