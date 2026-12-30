"""Executable Gherkin step definitions for PLT-771 observability requirements traceability."""
from __future__ import annotations

import pathlib
import re
import sys
from dataclasses import dataclass, field
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@dataclass
class TraceabilityScenarioContext:
    """Per-scenario state for PLT-771 Gherkin execution."""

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
    executed_steps: list[str] = field(default_factory=list)


def _load_runtime() -> dict[str, Any]:
    from observability_traceability.adapters import (
        InMemoryIdempotentTraceabilityStore,
        RepoTraceabilityEvidenceAdapter,
        SystemClock,
    )
    from observability_traceability.domain import (
        TraceabilityGapError,
        TraceabilityReviewRequest,
    )
    from observability_traceability.service import ObservabilityTraceabilityService

    return {
        "InMemoryIdempotentTraceabilityStore": InMemoryIdempotentTraceabilityStore,
        "RepoTraceabilityEvidenceAdapter": RepoTraceabilityEvidenceAdapter,
        "SystemClock": SystemClock,
        "TraceabilityGapError": TraceabilityGapError,
        "TraceabilityReviewRequest": TraceabilityReviewRequest,
        "ObservabilityTraceabilityService": ObservabilityTraceabilityService,
    }


def _build_service(ctx: TraceabilityScenarioContext) -> None:
    rt = _load_runtime()
    ctx.store = rt["InMemoryIdempotentTraceabilityStore"]()
    ctx.service = rt["ObservabilityTraceabilityService"](
        evidence_repo=rt["RepoTraceabilityEvidenceAdapter"](ctx.repo_root),
        audit_store=ctx.store,
        clock=rt["SystemClock"](),
    )


def step_given_choreography_ref(ctx: TraceabilityScenarioContext, choreography_ref: str) -> None:
    ctx.choreography_ref = choreography_ref
    _build_service(ctx)
    if not ctx.service.evidence_repo.artifact_exists(choreography_ref):
        raise AssertionError(f"Choreography reference missing: {choreography_ref}")


def step_when_valid_traceability_request_processed(
    ctx: TraceabilityScenarioContext, card_id: str
) -> None:
    rt = _load_runtime()
    ctx.before_record_count = len(ctx.store.list_records())
    ctx.before_audit_count = len(ctx.store.list_audit_entries())
    ctx.request = rt["TraceabilityReviewRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        requirement_id="REQ-SLO-svc-ln-loan-lifecycle-requests-availability",
        choreography_ref=ctx.choreography_ref,
        requirement_ref="slo/svc-ln-loan-lifecycle.yaml",
        telemetry_ref="prometheus/rules/generated/slo-svc-ln-loan-lifecycle.rules.yml",
        telemetry_signal="SLOAvailabilityBudgetBurn",
        verification_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
        actor_role="owner",
        idempotency_key="tr-step-001",
    )
    ctx.first_outcome = ctx.service.process_traceability(ctx.request)
    # Exercise idempotent repeat handling on the same key and payload
    ctx.replay_outcome = ctx.service.process_traceability(ctx.request)


def step_then_atomic_auditable_outcome(ctx: TraceabilityScenarioContext) -> None:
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


def step_given_malformed_traceability_request(
    ctx: TraceabilityScenarioContext, card_id: str
) -> None:
    rt = _load_runtime()
    _build_service(ctx)
    baseline = rt["TraceabilityReviewRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        requirement_id="REQ-SLO-svc-acc-accounts-ledger-requests-availability",
        choreography_ref="docs/README.md",
        requirement_ref="slo/svc-acc-accounts-ledger.yaml",
        telemetry_ref="prometheus/rules/generated/slo-svc-acc-accounts-ledger.rules.yml",
        telemetry_signal="SLOAvailabilityBudgetBurn",
        verification_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
        actor_role="owner",
        idempotency_key="tr-base-001",
    )
    ctx.service.process_traceability(baseline)
    ctx.before_record_count = len(ctx.store.list_records())
    ctx.before_audit_count = len(ctx.store.list_audit_entries())
    ctx.before_chain_head = ctx.store.list_audit_entries()[-1].entry_hash

    ctx.request = rt["TraceabilityReviewRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        requirement_id="REQ-GAP-001",
        choreography_ref="docs/README.md",
        requirement_ref="slo/svc-ln-loan-lifecycle.yaml",
        telemetry_ref="",
        telemetry_signal="",
        verification_ref="",
        actor_role="owner",
        idempotency_key="tr-bad-001",
    )


def step_when_domain_validates_traceability_request(ctx: TraceabilityScenarioContext) -> None:
    rt = _load_runtime()
    try:
        ctx.first_outcome = ctx.service.process_traceability(ctx.request)
    except rt["TraceabilityGapError"] as exc:
        ctx.error = exc


def step_then_fails_closed_zero_corruption(ctx: TraceabilityScenarioContext) -> None:
    if ctx.error is None:
        raise AssertionError("Expected TraceabilityGapError for missing telemetry/verification evidence")
    if ctx.first_outcome is not None:
        raise AssertionError("Malformed request must not produce a recorded outcome")
    codes = {issue.code for issue in ctx.error.report.issues}
    if "MISSING_TELEMETRY_EVIDENCE" not in codes or "MISSING_VERIFICATION_EVIDENCE" not in codes:
        raise AssertionError(
            f"Expected MISSING_TELEMETRY_EVIDENCE and MISSING_VERIFICATION_EVIDENCE, got {codes}"
        )
    if len(ctx.store.list_records()) != ctx.before_record_count:
        raise AssertionError("Records mutated on failed validation")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count:
        raise AssertionError("Audit log mutated on failed validation")
    if ctx.store.list_audit_entries()[-1].entry_hash != ctx.before_chain_head:
        raise AssertionError("Audit chain head changed on failed validation")
    if not ctx.service.verify_audit_chain().valid:
        raise AssertionError("Audit chain corrupted after rejected request")


STEP_PATTERNS: list[tuple[re.Pattern[str], Any]] = [
    (
        re.compile(r'^the PLT-BA service domain follows choreography reference "([^"]+)"$'),
        step_given_choreography_ref,
    ),
    (
        re.compile(r'^a valid observability traceability request for "([^"]+)" is processed$'),
        step_when_valid_traceability_request_processed,
    ),
    (
        re.compile(
            r"^the traceability operation completes atomically and records an auditable outcome$"
        ),
        step_then_atomic_auditable_outcome,
    ),
    (
        re.compile(r'^a malformed or out-of-policy traceability request for "([^"]+)"$'),
        step_given_malformed_traceability_request,
    ),
    (
        re.compile(r"^the PLT-BA domain validates the traceability request$"),
        step_when_domain_validates_traceability_request,
    ),
    (
        re.compile(
            r"^it fails closed with an explicit traceability error and zero state corruption$"
        ),
        step_then_fails_closed_zero_corruption,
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
        ctx = TraceabilityScenarioContext()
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
