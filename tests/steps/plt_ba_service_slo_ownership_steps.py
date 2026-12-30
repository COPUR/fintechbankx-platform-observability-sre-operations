"""Executable Gherkin step definitions for PLT-793 service SLO ownership input validation."""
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
    """Per-scenario state for PLT-793 Gherkin execution."""

    repo_root: pathlib.Path = ROOT
    choreography_ref: str = "docs/README.md"
    service: Any = None
    store: Any = None
    request: Any = None
    outcome: Any = None
    error: Exception | None = None
    before_record_count: int = 0
    before_audit_count: int = 0
    before_chain_head: str = ""
    executed_steps: list[str] = field(default_factory=list)


def _load_runtime() -> dict[str, Any]:
    from service_slo_ownership.adapters import (
        InMemoryOwnershipAuditStore,
        RepoSloEvidenceAdapter,
        SystemClock,
    )
    from service_slo_ownership.domain import (
        InputValidationError,
        ServiceSloOwnershipRequest,
    )
    from service_slo_ownership.service import ServiceSloOwnershipService

    return {
        "InMemoryOwnershipAuditStore": InMemoryOwnershipAuditStore,
        "RepoSloEvidenceAdapter": RepoSloEvidenceAdapter,
        "SystemClock": SystemClock,
        "InputValidationError": InputValidationError,
        "ServiceSloOwnershipRequest": ServiceSloOwnershipRequest,
        "ServiceSloOwnershipService": ServiceSloOwnershipService,
    }


def _build_service(ctx: ScenarioContext) -> None:
    rt = _load_runtime()
    ctx.store = rt["InMemoryOwnershipAuditStore"]()
    ctx.service = rt["ServiceSloOwnershipService"](
        evidence_repo=rt["RepoSloEvidenceAdapter"](ctx.repo_root),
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
    ctx.request = rt["ServiceSloOwnershipRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        service_id="svc-acc-accounts-ledger",
        namespace="corebanking",
        owner_role="corebanking-squad",
        slo_name="requests-availability",
        objective_pct=99.9,
        window_days=30,
        choreography_ref=ctx.choreography_ref,
        slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
        recovery_runbook_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
        actor_role="owner",
    )
    ctx.outcome = ctx.service.register_slo_ownership(ctx.request)


def step_then_atomic_auditable_outcome(ctx: ScenarioContext) -> None:
    if ctx.outcome is None:
        raise AssertionError("Expected a recorded ownership outcome")
    if ctx.outcome.record.service_id != "svc-acc-accounts-ledger":
        raise AssertionError(f"Unexpected service_id: {ctx.outcome.record.service_id}")
    if ctx.outcome.record.owner_role != "corebanking-squad":
        raise AssertionError(f"Unexpected owner_role: {ctx.outcome.record.owner_role}")
    if len(ctx.store.list_records()) != ctx.before_record_count + 1:
        raise AssertionError("Valid request must persist exactly one ownership record")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count + 1:
        raise AssertionError("Valid request must append exactly one audit entry")
    verification = ctx.service.verify_audit_chain()
    if not verification.valid or verification.entry_count != 1:
        raise AssertionError(f"Audit chain verification failed: {verification}")


def step_given_malformed_request(ctx: ScenarioContext, card_id: str) -> None:
    rt = _load_runtime()
    _build_service(ctx)
    baseline = rt["ServiceSloOwnershipRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        service_id="svc-pay-initiation-settlement",
        namespace="payments",
        owner_role="payments-squad",
        slo_name="requests-availability",
        objective_pct=99.9,
        window_days=30,
        choreography_ref="docs/README.md",
        slo_spec_ref="slo/svc-pay-initiation-settlement.yaml",
        recovery_runbook_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
        actor_role="owner",
    )
    ctx.service.register_slo_ownership(baseline)
    ctx.before_record_count = len(ctx.store.list_records())
    ctx.before_audit_count = len(ctx.store.list_audit_entries())
    ctx.before_chain_head = ctx.store.list_audit_entries()[-1].entry_hash

    ctx.request = rt["ServiceSloOwnershipRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        service_id="INVALID_SERVICE",
        namespace="",
        owner_role="person@example.invalid",
        slo_name="BAD SLO",
        objective_pct=150.0,
        window_days=0,
        choreography_ref="docs/README.md",
        slo_spec_ref="../outside/slo.yaml",
        recovery_runbook_ref="",
        actor_role="person@example.invalid",
    )


def step_when_domain_validates_request(ctx: ScenarioContext) -> None:
    rt = _load_runtime()
    try:
        ctx.outcome = ctx.service.register_slo_ownership(ctx.request)
    except rt["InputValidationError"] as exc:
        ctx.error = exc


def step_then_fails_closed_zero_corruption(ctx: ScenarioContext) -> None:
    if ctx.error is None:
        raise AssertionError("Expected InputValidationError for malformed SLO ownership input")
    if ctx.outcome is not None:
        raise AssertionError("Malformed request must not produce a recorded outcome")
    codes = {issue.code for issue in ctx.error.report.issues}
    expected = {
        "INVALID_SERVICE_ID",
        "INVALID_NAMESPACE",
        "ANONYMITY_VIOLATION",
        "INVALID_SLO_NAME",
        "INVALID_OBJECTIVE_TARGET",
        "INVALID_WINDOW_DAYS",
        "INVALID_PATH",
        "MISSING_RECOVERY_RUNBOOK",
    }
    missing = expected - codes
    if missing:
        raise AssertionError(f"Missing expected validation error codes: {sorted(missing)} (got {sorted(codes)})")
    if len(ctx.store.list_records()) != ctx.before_record_count:
        raise AssertionError("Records mutated on failed input validation")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count:
        raise AssertionError("Audit log mutated on failed input validation")
    if ctx.store.list_audit_entries()[-1].entry_hash != ctx.before_chain_head:
        raise AssertionError("Audit chain head changed on failed input validation")
    if not ctx.service.verify_audit_chain().valid:
        raise AssertionError("Audit chain corrupted after rejected request")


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
