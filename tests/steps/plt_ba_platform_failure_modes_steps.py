"""Executable Gherkin step definitions for PLT-769 / PLT-776 / PLT-801 failure mode & continuity reviews."""
from __future__ import annotations

import pathlib
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@dataclass
class ScenarioContext:
    """Per-scenario state for PLT-769 Gherkin execution."""

    repo_root: pathlib.Path = ROOT
    choreography_ref: str = "docs/README.md"
    service: Any = None
    store: Any = None
    request: Any = None
    first_outcome: Any = None
    replay_outcome: Any = None
    error: Exception | None = None
    before_record_count: int = 0
    before_audit_count: int = 0
    before_chain_head: str = ""
    audit_export: Any = None
    executed_steps: list[str] = field(default_factory=list)


def _load_runtime() -> dict[str, Any]:
    from failure_mode_continuity.adapters import (
        InMemoryIdempotentAuditStore,
        RepoContinuityEvidenceAdapter,
        SystemClock,
    )
    from failure_mode_continuity.domain import (
        ArchitectureGapError,
        FailureModeReviewRequest,
    )
    from failure_mode_continuity.service import FailureModeContinuityService

    return {
        "InMemoryIdempotentAuditStore": InMemoryIdempotentAuditStore,
        "RepoContinuityEvidenceAdapter": RepoContinuityEvidenceAdapter,
        "SystemClock": SystemClock,
        "ArchitectureGapError": ArchitectureGapError,
        "FailureModeReviewRequest": FailureModeReviewRequest,
        "FailureModeContinuityService": FailureModeContinuityService,
    }


def _build_service(ctx: ScenarioContext) -> None:
    rt = _load_runtime()
    ctx.store = rt["InMemoryIdempotentAuditStore"]()
    ctx.service = rt["FailureModeContinuityService"](
        evidence_repo=rt["RepoContinuityEvidenceAdapter"](ctx.repo_root),
        audit_store=ctx.store,
        clock=rt["SystemClock"](),
    )


def step_given_choreography_ref(ctx: ScenarioContext, choreography_ref: str) -> None:
    ctx.choreography_ref = choreography_ref
    _build_service(ctx)
    if not ctx.service.evidence_repo.artifact_exists(choreography_ref):
        raise AssertionError(f"Choreography reference missing: {choreography_ref}")


def step_when_valid_request_processed(ctx: ScenarioContext, card_id: str) -> None:
    rt = _load_runtime()
    ctx.before_record_count = len(ctx.store.list_records())
    ctx.before_audit_count = len(ctx.store.list_audit_entries())
    ctx.request = rt["FailureModeReviewRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        failure_mode_id="FM-OUTBOX-STALL-001",
        choreography_ref=ctx.choreography_ref,
        detection_ref="prometheus/rules/kafka-outbox.rules.yml",
        detection_signal="OutboxRelayStalled",
        recovery_ref="docs/runbooks/OutboxRelayStalled.md",
        rto_seconds=900,
        actor_role="owner",
        idempotency_key="fm-step-001",
    )
    ctx.first_outcome = ctx.service.process_review(ctx.request)
    # Exercise idempotent repeat handling on the same key and payload
    ctx.replay_outcome = ctx.service.process_review(ctx.request)


def step_then_atomic_auditable_outcome(ctx: ScenarioContext) -> None:
    if ctx.first_outcome is None or ctx.replay_outcome is None:
        raise AssertionError("Expected both initial and idempotent replay outcomes")
    if ctx.first_outcome.replayed:
        raise AssertionError("First execution must not be flagged as replayed")
    if not ctx.replay_outcome.replayed:
        raise AssertionError("Repeated identical request must be flagged as replayed")
    if ctx.replay_outcome.audit_entry.entry_hash != ctx.first_outcome.audit_entry.entry_hash:
        raise AssertionError("Idempotent replay must return identical audit entry hash")
    if len(ctx.store.list_records()) != ctx.before_record_count + 1:
        raise AssertionError("Repeated idempotent request must write exactly one record")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count + 1:
        raise AssertionError("Repeated idempotent request must append exactly one audit entry")
    verification = ctx.service.verify_audit_chain()
    if not verification.valid or verification.entry_count != 1:
        raise AssertionError(f"Audit chain verification failed: {verification}")


def step_given_malformed_request(ctx: ScenarioContext, card_id: str) -> None:
    rt = _load_runtime()
    _build_service(ctx)
    baseline = rt["FailureModeReviewRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        failure_mode_id="FM-HEALTH-DOWN-001",
        choreography_ref="docs/README.md",
        detection_ref="prometheus/rules/service-health.rules.yml",
        detection_signal="ServiceAllInstancesDown",
        recovery_ref="docs/runbooks/ServiceAllInstancesDown.md",
        rto_seconds=300,
        actor_role="owner",
        idempotency_key="fm-base-001",
    )
    ctx.service.process_review(baseline)
    ctx.before_record_count = len(ctx.store.list_records())
    ctx.before_audit_count = len(ctx.store.list_audit_entries())
    ctx.before_chain_head = ctx.store.list_audit_entries()[-1].entry_hash

    ctx.request = rt["FailureModeReviewRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        failure_mode_id="FM-GAP-001",
        choreography_ref="docs/README.md",
        detection_ref="",
        detection_signal="",
        recovery_ref="",
        rto_seconds=300,
        actor_role="owner",
        idempotency_key="fm-bad-001",
    )


def step_when_domain_validates_request(ctx: ScenarioContext) -> None:
    rt = _load_runtime()
    try:
        ctx.first_outcome = ctx.service.process_review(ctx.request)
    except rt["ArchitectureGapError"] as exc:
        ctx.error = exc


def step_then_fails_closed_zero_corruption(ctx: ScenarioContext) -> None:
    if ctx.error is None:
        raise AssertionError("Expected ArchitectureGapError for missing detection/recovery evidence")
    if ctx.first_outcome is not None:
        raise AssertionError("Malformed request must not produce a recorded outcome")
    codes = {issue.code for issue in ctx.error.report.issues}
    if "MISSING_DETECTION_EVIDENCE" not in codes or "MISSING_RECOVERY_EVIDENCE" not in codes:
        raise AssertionError(
            f"Expected MISSING_DETECTION_EVIDENCE and MISSING_RECOVERY_EVIDENCE, got {codes}"
        )
    if len(ctx.store.list_records()) != ctx.before_record_count:
        raise AssertionError("Records mutated on failed validation")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count:
        raise AssertionError("Audit log mutated on failed validation")
    if ctx.store.list_audit_entries()[-1].entry_hash != ctx.before_chain_head:
        raise AssertionError("Audit chain head changed on failed validation")
    if not ctx.service.verify_audit_chain().valid:
        raise AssertionError("Audit chain corrupted after rejected request")


def step_then_audit_trail_export_verifies(ctx: ScenarioContext, card_id: str) -> None:
    from failure_mode_continuity.domain import AuditTrailQuery, verify_audit_trail_export

    snapshot = ctx.service.query_audit_trail(AuditTrailQuery(card_id=card_id))
    if not snapshot.chain_valid or snapshot.total_entries != 1:
        raise AssertionError(f"Unexpected audit trail snapshot: {snapshot}")
    export = ctx.service.export_audit_trail(
        card_id=card_id, choreography_ref=ctx.choreography_ref
    )
    ctx.audit_export = export
    verification = verify_audit_trail_export(export.to_dict(), strict_anonymity=True)
    if not verification.valid or verification.entry_count != 1:
        raise AssertionError(f"Exported audit trail failed verification: {verification}")


def step_then_tampered_audit_trail_rejected(ctx: ScenarioContext) -> None:
    from failure_mode_continuity.domain import (
        AuditTrailIntegrityError,
        verify_audit_trail_export,
    )

    export = ctx.service.export_audit_trail(
        card_id=ctx.request.card_id, choreography_ref=ctx.choreography_ref
    )
    tampered = export.to_dict()
    tampered["entries"][0]["recovery_ref"] = "docs/runbooks/TamperedRunbook.md"
    verification = verify_audit_trail_export(tampered, strict_anonymity=True)
    if verification.valid:
        raise AssertionError("Tampered audit trail export must fail verification")
    try:
        ctx.service.require_valid_audit_trail_export(tampered)
    except AuditTrailIntegrityError:
        return
    raise AssertionError("Expected AuditTrailIntegrityError for tampered audit trail export")


def step_then_concurrent_continuity_updates_serialize(
    ctx: ScenarioContext, card_id: str
) -> None:
    rt = _load_runtime()
    concurrent_requests = [
        rt["FailureModeReviewRequest"](
            card_id=card_id,
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            failure_mode_id="FM-OUTBOX-STALL-001",
            choreography_ref=ctx.choreography_ref,
            detection_ref="prometheus/rules/kafka-outbox.rules.yml",
            detection_signal="OutboxRelayStalled",
            recovery_ref="docs/runbooks/OutboxRelayStalled.md",
            rto_seconds=600,
            actor_role="owner",
            idempotency_key="fm-conc-v2",
            expected_version=1,
        ),
        rt["FailureModeReviewRequest"](
            card_id=card_id,
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            failure_mode_id="FM-HEALTH-DOWN-002",
            choreography_ref=ctx.choreography_ref,
            detection_ref="prometheus/rules/service-health.rules.yml",
            detection_signal="ServiceAllInstancesDown",
            recovery_ref="docs/runbooks/ServiceAllInstancesDown.md",
            rto_seconds=300,
            actor_role="owner",
            idempotency_key="fm-conc-002",
            expected_version=0,
        ),
    ]
    outcomes = ctx.service.process_reviews_concurrent(concurrent_requests, max_workers=2)
    if len(outcomes) != 2:
        raise AssertionError(f"Expected 2 concurrent outcomes, got {len(outcomes)}")
    if ctx.store.current_version("FM-OUTBOX-STALL-001") != 2:
        raise AssertionError("Expected optimistic version bump to 2 for FM-OUTBOX-STALL-001")
    verification = ctx.service.verify_audit_trail()
    if not verification.valid or verification.entry_count != 3:
        raise AssertionError(f"Audit trail invalid after concurrent updates: {verification}")


def step_then_stale_concurrent_continuity_rejected(ctx: ScenarioContext) -> None:
    from failure_mode_continuity.domain import ConcurrencyConflictError

    rt = _load_runtime()
    competing = [
        rt["FailureModeReviewRequest"](
            card_id=ctx.request.card_id,
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            failure_mode_id="FM-HEALTH-DOWN-001",
            choreography_ref="docs/README.md",
            detection_ref="prometheus/rules/service-health.rules.yml",
            detection_signal="ServiceAllInstancesDown",
            recovery_ref="docs/runbooks/ServiceAllInstancesDown.md",
            rto_seconds=250 + idx * 10,
            actor_role="owner",
            idempotency_key=f"fm-race-{idx}",
            expected_version=1,
        )
        for idx in range(2)
    ]

    def _run(req: Any) -> str:
        try:
            ctx.service.process_review(req)
            return "ok"
        except ConcurrencyConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_run, competing))
    if results.count("ok") != 1 or results.count("conflict") != 1:
        raise AssertionError(
            f"Expected 1 winner and 1 ConcurrencyConflictError, got {results}"
        )
    if ctx.store.current_version("FM-HEALTH-DOWN-001") != 2:
        raise AssertionError("Expected version 2 after single concurrent winner")
    if not ctx.service.verify_audit_trail().valid:
        raise AssertionError("Audit trail corrupted after concurrent conflict")


STEP_PATTERNS: list[tuple[re.Pattern[str], Any]] = [
    (
        re.compile(r'^the PLT-BA service domain follows choreography reference "([^"]+)"$'),
        step_given_choreography_ref,
    ),
    (
        re.compile(r'^a valid domain request for "([^"]+)" is processed$'),
        step_when_valid_request_processed,
    ),
    (
        re.compile(r"^the operation completes atomically and records an auditable outcome$"),
        step_then_atomic_auditable_outcome,
    ),
    (
        re.compile(r'^the audit trail export for "([^"]+)" verifies cleanly with intact hash chain$'),
        step_then_audit_trail_export_verifies,
    ),
    (
        re.compile(
            r'^concurrent continuity updates for "([^"]+)" serialize safely with optimistic version control and an intact audit hash chain$'
        ),
        step_then_concurrent_continuity_updates_serialize,
    ),
    (
        re.compile(r'^a malformed or out-of-policy request for "([^"]+)"$'),
        step_given_malformed_request,
    ),
    (
        re.compile(r"^the PLT-BA domain validates the request$"),
        step_when_domain_validates_request,
    ),
    (
        re.compile(r"^it fails closed with an explicit error and zero state corruption$"),
        step_then_fails_closed_zero_corruption,
    ),
    (
        re.compile(r"^any tampering with the audit trail export is rejected fail-closed$"),
        step_then_tampered_audit_trail_rejected,
    ),
    (
        re.compile(
            r"^a stale-version concurrent continuity update is rejected fail-closed with zero state corruption$"
        ),
        step_then_stale_concurrent_continuity_rejected,
    ),
]


def parse_feature_scenarios(feature_path: pathlib.Path) -> list[tuple[str, list[str]]]:
    scenarios: list[tuple[str, list[str]]] = []
    current_name: str | None = None
    current_steps: list[str] = []

    for raw_line in feature_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("@"):
            continue
        if line.startswith("Scenario:"):
            if current_name is not None:
                scenarios.append((current_name, current_steps))
            current_name = line.split("Scenario:", 1)[1].strip()
            current_steps = []
        elif re.match(r"^(Given|When|Then|And|But)\s+", line):
            current_steps.append(re.sub(r"^(Given|When|Then|And|But)\s+", "", line))

    if current_name is not None:
        scenarios.append((current_name, current_steps))
    return scenarios


def run_feature_file(feature_path: pathlib.Path) -> list[tuple[str, list[str]]]:
    scenarios = parse_feature_scenarios(feature_path)
    if not scenarios:
        raise AssertionError(f"No scenarios found in {feature_path}")

    executed: list[tuple[str, list[str]]] = []
    for scenario_name, step_lines in scenarios:
        ctx = ScenarioContext()
        for step_text in step_lines:
            matched = False
            for pattern, handler in STEP_PATTERNS:
                m = pattern.match(step_text)
                if m:
                    handler(ctx, *m.groups())
                    ctx.executed_steps.append(step_text)
                    matched = True
                    break
            if not matched:
                raise AssertionError(
                    f"Unmatched Gherkin step in scenario '{scenario_name}': {step_text}"
                )
        executed.append((scenario_name, ctx.executed_steps))
    return executed
