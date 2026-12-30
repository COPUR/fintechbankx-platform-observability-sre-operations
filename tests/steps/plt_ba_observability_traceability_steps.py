"""Executable Gherkin step definitions for PLT-780 / PLT-797 observability traceability."""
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
class ScenarioContext:
    """Mutable per-scenario execution context for Gherkin steps."""

    repo_root: pathlib.Path = ROOT
    choreography_ref: str = "docs/README.md"
    service: Any = None
    store: Any = None
    request: Any = None
    outcome: Any = None
    error: Exception | None = None
    before_audit_count: int = 0
    before_record_count: int = 0
    before_chain_head: str = ""
    executed_steps: list[str] = field(default_factory=list)


def _load_runtime() -> dict[str, Any]:
    """Import production domain, adapters, and service modules."""
    from observability_traceability.adapters import (
        InMemoryAuditStore,
        RepoEvidenceAdapter,
        SystemClock,
    )
    from observability_traceability.domain import (
        TraceabilityRequest,
        TraceabilityValidationError,
    )
    from observability_traceability.service import ObservabilityTraceabilityService

    return {
        "InMemoryAuditStore": InMemoryAuditStore,
        "RepoEvidenceAdapter": RepoEvidenceAdapter,
        "SystemClock": SystemClock,
        "TraceabilityRequest": TraceabilityRequest,
        "TraceabilityValidationError": TraceabilityValidationError,
        "ObservabilityTraceabilityService": ObservabilityTraceabilityService,
    }


def _build_service(ctx: ScenarioContext) -> None:
    rt = _load_runtime()
    ctx.store = rt["InMemoryAuditStore"]()
    evidence = rt["RepoEvidenceAdapter"](ctx.repo_root)
    ctx.service = rt["ObservabilityTraceabilityService"](
        evidence_repo=evidence,
        audit_store=ctx.store,
        clock=rt["SystemClock"](),
    )


def step_given_choreography_ref(ctx: ScenarioContext, choreography_ref: str) -> None:
    """Initialize the PLT-BA service domain bound to a choreography reference."""
    ctx.choreography_ref = choreography_ref
    _build_service(ctx)
    if not ctx.service.evidence_repo.artifact_exists(choreography_ref):
        raise AssertionError(f"Choreography reference missing: {choreography_ref}")


def step_when_valid_request_processed(ctx: ScenarioContext, card_id: str) -> None:
    """Submit a valid observability traceability request for the given card."""
    rt = _load_runtime()
    ctx.before_audit_count = len(ctx.store.list_audit_entries())
    ctx.before_record_count = len(ctx.store.list_traces())
    ctx.request = rt["TraceabilityRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        requirement_id="REQ-OBS-AVAIL-001",
        choreography_ref=ctx.choreography_ref,
        source="slo/svc-acc-accounts-ledger.yaml",
        indicator="requests-availability",
        runbook_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
        actor_role="owner",
        idempotency_key="step-req-001",
    )
    ctx.outcome = ctx.service.process_request(ctx.request)


def step_then_atomic_auditable_outcome(ctx: ScenarioContext) -> None:
    """Verify atomic persistence and valid tamper-evident audit trail."""
    if ctx.outcome is None:
        raise AssertionError("Expected a recorded traceability outcome, got None")
    if ctx.outcome.trace.state.value != "RECORDED":
        raise AssertionError(f"Expected RECORDED state, got {ctx.outcome.trace.state}")
    if ctx.outcome.audit_entry.card_id != ctx.request.card_id:
        raise AssertionError("Audit entry card_id mismatch")
    if ctx.outcome.audit_entry.from_state.value != "VALIDATED":
        raise AssertionError(
            f"Expected transition from VALIDATED, got {ctx.outcome.audit_entry.from_state}"
        )
    if ctx.outcome.audit_entry.to_state.value != "RECORDED":
        raise AssertionError(
            f"Expected transition to RECORDED, got {ctx.outcome.audit_entry.to_state}"
        )
    if len(ctx.store.list_traces()) != ctx.before_record_count + 1:
        raise AssertionError("Trace store did not persist exactly one atomic record")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count + 1:
        raise AssertionError("Audit trail did not append exactly one audit entry")
    verification = ctx.service.verify_audit_chain()
    if not verification.valid or verification.entry_count != 1:
        raise AssertionError(f"Audit chain verification failed: {verification}")


def step_given_malformed_request(ctx: ScenarioContext, card_id: str) -> None:
    """Prepare a service with a committed baseline plus an incomplete request."""
    rt = _load_runtime()
    _build_service(ctx)
    baseline = rt["TraceabilityRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        requirement_id="REQ-OBS-BASELINE-001",
        choreography_ref="docs/README.md",
        source="prometheus/rules/service-health.rules.yml",
        indicator="ServiceAllInstancesDown",
        runbook_ref="docs/runbooks/ServiceAllInstancesDown.md",
        actor_role="owner",
        idempotency_key="step-base-001",
    )
    ctx.service.process_request(baseline)
    ctx.before_record_count = len(ctx.store.list_traces())
    ctx.before_audit_count = len(ctx.store.list_audit_entries())
    ctx.before_chain_head = ctx.store.list_audit_entries()[-1].entry_hash

    ctx.request = rt["TraceabilityRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        requirement_id="REQ-OBS-INCOMPLETE-001",
        choreography_ref="docs/README.md",
        source="",
        indicator="",
        runbook_ref=None,
        actor_role="owner",
        idempotency_key="step-bad-001",
    )


def step_when_domain_validates_request(ctx: ScenarioContext) -> None:
    """Execute validation and capture the fail-closed domain error."""
    rt = _load_runtime()
    try:
        ctx.outcome = ctx.service.process_request(ctx.request)
    except rt["TraceabilityValidationError"] as exc:
        ctx.error = exc


def step_then_fails_closed_zero_corruption(ctx: ScenarioContext) -> None:
    """Verify explicit incomplete-requirement error and untouched prior state."""
    if ctx.error is None:
        raise AssertionError("Expected TraceabilityValidationError, but request succeeded")
    if ctx.outcome is not None:
        raise AssertionError("Malformed request must not produce a recorded outcome")
    codes = {issue.code for issue in ctx.error.report.issues}
    if "MISSING_SOURCE" not in codes or "MISSING_INDICATOR" not in codes:
        raise AssertionError(f"Expected MISSING_SOURCE and MISSING_INDICATOR, got {codes}")
    if len(ctx.store.list_traces()) != ctx.before_record_count:
        raise AssertionError("Trace store was mutated on failed validation")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count:
        raise AssertionError("Audit log was mutated on failed validation")
    if ctx.store.list_audit_entries()[-1].entry_hash != ctx.before_chain_head:
        raise AssertionError("Audit chain head hash changed on failed validation")
    verification = ctx.service.verify_audit_chain()
    if not verification.valid:
        raise AssertionError(f"Audit chain corrupted after rejected request: {verification}")


def step_then_schema_valid_raw_payload_validates(ctx: ScenarioContext, card_id: str) -> None:
    """Validate a schema-valid raw traceability payload with zero state writes."""
    before_traces = len(ctx.store.list_traces())
    before_entries = len(ctx.store.list_audit_entries())
    raw_payload = {
        "card_id": card_id,
        "use_case_id": "UC-BA-01",
        "feature_set_id": "BA-FS-01",
        "feature_id": "BA-F01",
        "requirement_id": "REQ-OBS-AVAIL-002",
        "choreography_ref": ctx.choreography_ref,
        "source": "slo/svc-acc-accounts-ledger.yaml",
        "indicator": "requests-availability",
        "runbook_ref": "docs/runbooks/SLOAvailabilityBudgetBurn.md",
        "actor_role": "owner",
        "idempotency_key": "step-raw-req-001",
    }
    report = ctx.service.validate_raw_request_payload(raw_payload)
    if not report.complete:
        raise AssertionError(f"Expected complete raw validation report, got {report.issues}")
    if len(ctx.store.list_traces()) != before_traces:
        raise AssertionError("Raw traceability validation must perform zero trace writes")
    if len(ctx.store.list_audit_entries()) != before_entries:
        raise AssertionError("Raw traceability validation must perform zero audit writes")


def step_then_malformed_raw_payloads_rejected(ctx: ScenarioContext) -> None:
    """Verify malformed raw payloads fail closed with zero state corruption."""
    from observability_traceability.domain import TraceabilityInputError

    before_traces = len(ctx.store.list_traces())
    before_entries = len(ctx.store.list_audit_entries())
    before_head = ctx.store.head_hash()

    malformed_samples = [
        {
            "card_id": "PLT-797",
            "use_case_id": "UC-BA-01",
            "feature_set_id": "BA-FS-01",
            "feature_id": "BA-F01",
            "requirement_id": "REQ-BAD-RAW-1",
            "choreography_ref": "docs/README.md",
            "source": "slo/svc-acc-accounts-ledger.yaml",
            "indicator": "requests-availability",
            "runbook_ref": None,
            "actor_role": "owner",
            "idempotency_key": "step-raw-bad-1",
            "unexpected_key": "inject",
        },
        {
            "card_id": "PLT-797\nINJECT",
            "use_case_id": "UC-BA-01",
            "feature_set_id": "BA-FS-01",
            "feature_id": "BA-F01",
            "requirement_id": "REQ-BAD-RAW-2",
            "choreography_ref": "docs/README.md",
            "source": "slo/svc-acc-accounts-ledger.yaml",
            "indicator": "requests-availability",
            "runbook_ref": None,
            "actor_role": "owner",
            "idempotency_key": "step-raw-bad-2",
        },
    ]
    for sample in malformed_samples:
        try:
            ctx.service.process_raw_request_payload(sample)
        except TraceabilityInputError:
            continue
        raise AssertionError(f"Expected TraceabilityInputError for malformed payload: {sample}")

    if len(ctx.store.list_traces()) != before_traces:
        raise AssertionError("Malformed raw payload mutated trace store")
    if len(ctx.store.list_audit_entries()) != before_entries:
        raise AssertionError("Malformed raw payload mutated audit entries")
    if ctx.store.head_hash() != before_head:
        raise AssertionError("Malformed raw payload changed audit head hash")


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
        re.compile(
            r'^a schema-valid raw traceability payload for "([^"]+)" parses and validates cleanly with zero state writes$'
        ),
        step_then_schema_valid_raw_payload_validates,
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
        re.compile(
            r"^malformed raw traceability payloads are rejected fail-closed with zero state corruption$"
        ),
        step_then_malformed_raw_payloads_rejected,
    ),
]


def parse_feature_scenarios(feature_path: pathlib.Path) -> list[tuple[str, list[str]]]:
    """Parse Scenario names and Given/When/Then/And steps from a Gherkin file."""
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
            step_text = re.sub(r"^(Given|When|Then|And|But)\s+", "", line)
            current_steps.append(step_text)

    if current_name is not None:
        scenarios.append((current_name, current_steps))
    return scenarios


def run_feature_file(feature_path: pathlib.Path) -> list[tuple[str, list[str]]]:
    """Execute every scenario and step in the Gherkin feature file."""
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
