"""Application service for concurrency-safe service SLO ownership & recovery docs."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from service_slo_ownership.domain import (
    GENESIS_HASH,
    AuditChainVerification,
    ConcurrencyConflictError,
    IdempotencyConflictError,
    OwnershipState,
    SloArchitectureGapError,
    SloGapIssue,
    SloGapReport,
    SloOwnershipAuditEntry,
    SloOwnershipAuditSummary,
    SloOwnershipOutcome,
    SloOwnershipRecord,
    SloOwnershipRequest,
    assert_valid_transition,
    is_safe_repo_relative_path,
    is_valid_owner_role,
)
from service_slo_ownership.ports import (
    ClockPort,
    ConcurrentOwnershipStorePort,
    SloEvidencePort,
)


class ServiceSloOwnershipService:
    """Coordinates fail-closed gap detection, optimistic CAS updates, and concurrent batching."""

    def __init__(
        self,
        *,
        evidence_repo: SloEvidencePort,
        ownership_store: ConcurrentOwnershipStorePort,
        clock: ClockPort,
        strict_anonymity: bool = True,
    ) -> None:
        self.evidence_repo = evidence_repo
        self.ownership_store = ownership_store
        self.clock = clock
        self.strict_anonymity = strict_anonymity

    def validate_ownership(self, request: SloOwnershipRequest) -> SloGapReport:
        """FP2: Validate SLO ownership & recovery documentation with zero state writes (0 W)."""
        issues: list[SloGapIssue] = []

        if not request.card_id.strip():
            issues.append(SloGapIssue("MISSING_CARD_ID", "card_id", "card_id is required"))
        if not request.use_case_id.strip():
            issues.append(
                SloGapIssue("MISSING_USE_CASE_ID", "use_case_id", "use_case_id is required")
            )
        if not request.feature_set_id.strip():
            issues.append(
                SloGapIssue(
                    "MISSING_FEATURE_SET_ID", "feature_set_id", "feature_set_id is required"
                )
            )
        if not request.feature_id.strip():
            issues.append(
                SloGapIssue("MISSING_FEATURE_ID", "feature_id", "feature_id is required")
            )
        if not request.service_id.strip():
            issues.append(
                SloGapIssue("MISSING_SERVICE_ID", "service_id", "service_id is required")
            )
        if not request.slo_name.strip():
            issues.append(SloGapIssue("MISSING_SLO_NAME", "slo_name", "slo_name is required"))
        if not request.idempotency_key.strip():
            issues.append(
                SloGapIssue(
                    "MISSING_IDEMPOTENCY_KEY", "idempotency_key", "idempotency_key is required"
                )
            )

        if request.objective_target <= 0.0 or request.objective_target > 100.0:
            issues.append(
                SloGapIssue(
                    "INVALID_OBJECTIVE_TARGET",
                    "objective_target",
                    "objective_target must be in (0, 100]",
                )
            )
        if request.expected_version < 0:
            issues.append(
                SloGapIssue(
                    "INVALID_EXPECTED_VERSION",
                    "expected_version",
                    "expected_version must be >= 0",
                )
            )

        owner = request.owner_role.strip()
        if not owner:
            issues.append(SloGapIssue("MISSING_OWNER", "owner_role", "SLO owner role is required"))
        elif self.strict_anonymity and not is_valid_owner_role(owner):
            issues.append(
                SloGapIssue(
                    "ANONYMITY_VIOLATION",
                    "owner_role",
                    "owner_role must be a canonical squad/role identifier without personal identity",
                )
            )

        if self.strict_anonymity and not is_valid_owner_role(request.actor_role):
            issues.append(
                SloGapIssue(
                    "ANONYMITY_VIOLATION",
                    "actor_role",
                    "actor_role must be a canonical role identifier without personal identity",
                )
            )

        choreography = request.choreography_ref.strip()
        if not choreography:
            issues.append(
                SloGapIssue(
                    "MISSING_CHOREOGRAPHY_REF", "choreography_ref", "choreography_ref is required"
                )
            )
        elif not is_safe_repo_relative_path(choreography):
            issues.append(
                SloGapIssue(
                    "INVALID_PATH",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' must be a safe repo-relative path",
                )
            )
        elif not self.evidence_repo.artifact_exists(choreography):
            issues.append(
                SloGapIssue(
                    "CHOREOGRAPHY_REF_NOT_FOUND",
                    "choreography_ref",
                    f"choreography_ref '{choreography}' does not exist",
                )
            )

        spec = request.slo_spec_ref.strip()
        spec_valid = False
        if not spec:
            issues.append(
                SloGapIssue("MISSING_SLO_SPEC", "slo_spec_ref", "slo_spec_ref is required")
            )
        elif not is_safe_repo_relative_path(spec):
            issues.append(
                SloGapIssue(
                    "INVALID_PATH",
                    "slo_spec_ref",
                    f"slo_spec_ref '{spec}' must be a safe repo-relative path",
                )
            )
        elif not self.evidence_repo.artifact_exists(spec):
            issues.append(
                SloGapIssue(
                    "SLO_SPEC_NOT_FOUND",
                    "slo_spec_ref",
                    f"slo spec '{spec}' does not exist",
                )
            )
        else:
            spec_valid = True

        if spec_valid and request.slo_name.strip() and not self.evidence_repo.slo_exists(
            spec, request.slo_name.strip()
        ):
            issues.append(
                SloGapIssue(
                    "SLO_NOT_FOUND_IN_SPEC",
                    "slo_name",
                    f"SLO '{request.slo_name}' not found in '{spec}'",
                )
            )

        runbook = request.recovery_runbook_ref.strip()
        if not runbook:
            issues.append(
                SloGapIssue(
                    "MISSING_RECOVERY_RUNBOOK",
                    "recovery_runbook_ref",
                    "recovery_runbook_ref is required",
                )
            )
        elif not is_safe_repo_relative_path(runbook):
            issues.append(
                SloGapIssue(
                    "INVALID_PATH",
                    "recovery_runbook_ref",
                    f"recovery_runbook_ref '{runbook}' must be a safe repo-relative path",
                )
            )
        elif not self.evidence_repo.artifact_exists(runbook):
            issues.append(
                SloGapIssue(
                    "RUNBOOK_NOT_FOUND",
                    "recovery_runbook_ref",
                    f"recovery runbook '{runbook}' does not exist",
                )
            )

        return SloGapReport(
            card_id=request.card_id,
            service_id=request.service_id,
            slo_name=request.slo_name,
            slo_spec_ref=request.slo_spec_ref,
            owner_role=request.owner_role,
            recovery_runbook_ref=request.recovery_runbook_ref,
            issues=tuple(issues),
        )

    def process_ownership(self, request: SloOwnershipRequest) -> SloOwnershipOutcome:
        """FP1: Concurrency-safe, optimistic-locked atomic recording of SLO ownership."""
        digest = request.payload_digest()
        with self.ownership_store.lock():
            existing = self.ownership_store.get_by_idempotency_key(request.idempotency_key)
            if existing is not None:
                existing_digest, existing_outcome = existing
                if existing_digest != digest:
                    raise IdempotencyConflictError(
                        f"Idempotency key '{request.idempotency_key}' already committed with different payload"
                    )
                return SloOwnershipOutcome(
                    record=existing_outcome.record,
                    audit_entry=existing_outcome.audit_entry,
                    replayed=True,
                )

            state = OwnershipState.DRAFT
            report = self.validate_ownership(request)
            if not report.complete:
                assert_valid_transition(state, OwnershipState.REJECTED)
                raise SloArchitectureGapError(report)

            actual_version = self.ownership_store.current_version(request.objective_key)
            if actual_version != request.expected_version:
                raise ConcurrencyConflictError(
                    objective_key=request.objective_key,
                    expected_version=request.expected_version,
                    actual_version=actual_version,
                )

            assert_valid_transition(state, OwnershipState.VALIDATED)
            state = OwnershipState.VALIDATED
            assert_valid_transition(state, OwnershipState.RECORDED)

            next_version = actual_version + 1
            timestamp_utc = self.clock.now_utc_iso()
            sequence = self.ownership_store.next_sequence()
            previous_hash = self.ownership_store.head_hash()
            entry_hash = SloOwnershipAuditEntry.compute_hash(
                sequence=sequence,
                previous_hash=previous_hash,
                timestamp_utc=timestamp_utc,
                card_id=request.card_id,
                service_id=request.service_id,
                slo_name=request.slo_name,
                version=next_version,
                from_state=state,
                to_state=OwnershipState.RECORDED,
                choreography_ref=request.choreography_ref,
                slo_spec_ref=request.slo_spec_ref,
                owner_role=request.owner_role,
                recovery_runbook_ref=request.recovery_runbook_ref,
                actor_role=request.actor_role,
                idempotency_key=request.idempotency_key,
            )
            record = SloOwnershipRecord(
                card_id=request.card_id,
                use_case_id=request.use_case_id,
                feature_set_id=request.feature_set_id,
                feature_id=request.feature_id,
                service_id=request.service_id,
                slo_name=request.slo_name,
                objective_target=request.objective_target,
                choreography_ref=request.choreography_ref,
                slo_spec_ref=request.slo_spec_ref,
                owner_role=request.owner_role,
                recovery_runbook_ref=request.recovery_runbook_ref,
                version=next_version,
                state=OwnershipState.RECORDED,
                recorded_at_utc=timestamp_utc,
            )
            entry = SloOwnershipAuditEntry(
                sequence=sequence,
                previous_hash=previous_hash,
                timestamp_utc=timestamp_utc,
                card_id=request.card_id,
                service_id=request.service_id,
                slo_name=request.slo_name,
                version=next_version,
                from_state=state,
                to_state=OwnershipState.RECORDED,
                choreography_ref=request.choreography_ref,
                slo_spec_ref=request.slo_spec_ref,
                owner_role=request.owner_role,
                recovery_runbook_ref=request.recovery_runbook_ref,
                actor_role=request.actor_role,
                idempotency_key=request.idempotency_key,
                entry_hash=entry_hash,
            )
            self.ownership_store.commit_atomic_cas(
                request.idempotency_key, digest, request.expected_version, record, entry
            )
            return SloOwnershipOutcome(record=record, audit_entry=entry, replayed=False)

    def process_batch_concurrent(
        self,
        requests: list[SloOwnershipRequest],
        *,
        max_workers: int = 4,
    ) -> list[SloOwnershipOutcome]:
        """Process a batch of ownership requests concurrently using bounded worker threads."""
        if max_workers <= 0:
            raise ValueError("max_workers must be positive")
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            return list(pool.map(self.process_ownership, requests))

    def verify_audit_chain(self) -> AuditChainVerification:
        """Verify monotonic sequence, previous_hash linkage, and SHA-256 entry digests."""
        entries = self.ownership_store.list_audit_entries()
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
        max_workers: int = 4,
    ) -> SloOwnershipAuditSummary:
        """Audit all slo/*.yaml service objectives concurrently with idempotent CAS recording."""
        candidates = self.evidence_repo.discover_service_objectives()
        requests = [
            SloOwnershipRequest(
                card_id=card_id,
                use_case_id=use_case_id,
                feature_set_id=feature_set_id,
                feature_id=feature_id,
                service_id=str(item["service_id"]),
                slo_name=str(item["slo_name"]),
                objective_target=float(item["objective_target"]),
                choreography_ref=choreography_ref,
                slo_spec_ref=str(item["slo_spec_ref"]),
                owner_role=str(item["owner_role"]),
                recovery_runbook_ref=str(item["recovery_runbook_ref"]),
                actor_role=actor_role,
                idempotency_key=f"{card_id}:slo:{item['service_id']}:{item['slo_name']}",
                expected_version=0,
            )
            for item in candidates
        ]

        recorded = 0
        replayed = 0
        gaps: list[SloGapReport] = []

        def _run_one(req: SloOwnershipRequest) -> tuple[str, SloGapReport | None]:
            try:
                out = self.process_ownership(req)
                return ("replayed" if out.replayed else "recorded", None)
            except SloArchitectureGapError as exc:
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
        return SloOwnershipAuditSummary(
            choreography_ref=choreography_ref,
            recorded_count=recorded,
            replayed_count=replayed,
            gap_reports=tuple(gaps),
            chain_verification=verification,
        )
