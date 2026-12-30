"""Executable Gherkin step definitions for PLT-774 SLO ownership & recovery audit trail."""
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
    """Per-scenario state for PLT-774 Gherkin execution."""

    repo_root: pathlib.Path = ROOT
    choreography_ref: str = "docs/README.md"
    service: Any = None
    store: Any = None
    request: Any = None
    first_outcome: Any = None
    second_outcome: Any = None
    error: Exception | None = None
    before_record_count: int = 0
    before_audit_count: int = 0
    before_chain_head: str = ""
    executed_steps: list[str] = field(default_factory=list)


def _load_runtime() -> dict[str, Any]:
    from service_slo_ownership.adapters import (
        InMemorySloOwnershipAuditStore,
        RepoSloEvidenceAdapter,
        SystemClock,
    )
    from service_slo_ownership.domain import (
        SloOwnershipRequest,
        SloOwnershipValidationError,
    )
    from service_slo_ownership.service import ServiceSloOwnershipService

    return {
        "InMemorySloOwnershipAuditStore": InMemorySloOwnershipAuditStore,
        "RepoSloEvidenceAdapter": RepoSloEvidenceAdapter,
        "SystemClock": SystemClock,
        "SloOwnershipRequest": SloOwnershipRequest,
        "SloOwnershipValidationError": SloOwnershipValidationError,
        "ServiceSloOwnershipService": ServiceSloOwnershipService,
    }


def _build_service(ctx: ScenarioContext) -> None:
    rt = _load_runtime()
    ctx.store = rt["InMemorySloOwnershipAuditStore"]()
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
    first_req = rt["SloOwnershipRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        service_id="svc-acc-accounts-ledger",
        objective_name="requests-availability",
        objective_target=99.9,
        owner_role="corebanking-squad",
        choreography_ref=ctx.choreography_ref,
        slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
        generated_rule_ref="prometheus/rules/generated/slo-svc-acc-accounts-ledger.rules.yml",
        alert_name="SLOAvailabilityBudgetBurn",
        recovery_doc_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
        actor_role="owner",
        change_reason="baseline-slo-ownership-verification",
    )
    second_req = rt["SloOwnershipRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        service_id="svc-acc-accounts-ledger",
        objective_name="requests-latency",
        objective_target=99.0,
        owner_role="corebanking-squad",
        choreography_ref=ctx.choreography_ref,
        slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
        generated_rule_ref="prometheus/rules/generated/slo-svc-acc-accounts-ledger.rules.yml",
        alert_name="SLOLatencyBudgetBurn",
        recovery_doc_ref="docs/runbooks/SLOLatencyBudgetBurn.md",
        actor_role="owner",
        change_reason="latency-slo-ownership-verification",
    )
    ctx.request = first_req
    ctx.first_outcome = ctx.service.record_ownership(first_req)
    ctx.second_outcome = ctx.service.record_ownership(second_req)


def step_then_atomic_auditable_outcome(ctx: ScenarioContext) -> None:
    if ctx.first_outcome is None or ctx.second_outcome is None:
        raise AssertionError("Expected both SLO ownership audit outcomes")
    if len(ctx.store.list_records()) != ctx.before_record_count + 2:
        raise AssertionError("Expected exactly two committed SLO ownership records")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count + 2:
        raise AssertionError("Expected exactly two hash-chained audit trail entries")
    if ctx.second_outcome.audit_entry.previous_hash != ctx.first_outcome.audit_entry.entry_hash:
        raise AssertionError("Second audit entry must chain to first audit entry hash")
    verification = ctx.service.verify_audit_trail()
    if not verification.valid or verification.entry_count != 2:
        raise AssertionError(f"Audit trail verification failed: {verification}")
    trail = ctx.service.query_audit_trail(service_id="svc-acc-accounts-ledger")
    if len(trail) != 2:
        raise AssertionError(f"Expected 2 audit trail entries for service, got {len(trail)}")


def step_given_malformed_request(ctx: ScenarioContext, card_id: str) -> None:
    rt = _load_runtime()
    _build_service(ctx)
    baseline = rt["SloOwnershipRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        service_id="svc-pay-initiation-settlement",
        objective_name="requests-availability",
        objective_target=99.9,
        owner_role="payments-squad",
        choreography_ref="docs/README.md",
        slo_spec_ref="slo/svc-pay-initiation-settlement.yaml",
        generated_rule_ref="prometheus/rules/generated/slo-svc-pay-initiation-settlement.rules.yml",
        alert_name="SLOAvailabilityBudgetBurn",
        recovery_doc_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
        actor_role="owner",
        change_reason="baseline",
    )
    ctx.service.record_ownership(baseline)
    ctx.before_record_count = len(ctx.store.list_records())
    ctx.before_audit_count = len(ctx.store.list_audit_entries())
    ctx.before_chain_head = ctx.store.list_audit_entries()[-1].entry_hash

    ctx.request = rt["SloOwnershipRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        service_id="svc-pay-initiation-settlement",
        objective_name="requests-availability",
        objective_target=99.9,
        owner_role="person@example.invalid",
        choreography_ref="docs/README.md",
        slo_spec_ref="slo/svc-pay-initiation-settlement.yaml",
        generated_rule_ref="prometheus/rules/generated/slo-svc-pay-initiation-settlement.rules.yml",
        alert_name="SLOAvailabilityBudgetBurn",
        recovery_doc_ref="",
        actor_role="owner",
        change_reason="invalid-owner-and-missing-recovery",
    )


def step_when_domain_validates_request(ctx: ScenarioContext) -> None:
    rt = _load_runtime()
    try:
        ctx.first_outcome = ctx.service.record_ownership(ctx.request)
    except rt["SloOwnershipValidationError"] as exc:
        ctx.error = exc


def step_then_fails_closed_zero_corruption(ctx: ScenarioContext) -> None:
    if ctx.error is None:
        raise AssertionError("Expected SloOwnershipValidationError for invalid ownership/recovery")
    if ctx.first_outcome is not None:
        raise AssertionError("Malformed request must not produce a committed outcome")
    codes = {issue.code for issue in ctx.error.report.issues}
    if "ANONYMITY_VIOLATION" not in codes or "MISSING_RECOVERY_DOC" not in codes:
        raise AssertionError(
            f"Expected ANONYMITY_VIOLATION and MISSING_RECOVERY_DOC, got {codes}"
        )
    if len(ctx.store.list_records()) != ctx.before_record_count:
        raise AssertionError("Records mutated on failed validation")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count:
        raise AssertionError("Audit trail mutated on failed validation")
    if ctx.store.list_audit_entries()[-1].entry_hash != ctx.before_chain_head:
        raise AssertionError("Audit trail head changed on failed validation")
    if not ctx.service.verify_audit_trail().valid:
        raise AssertionError("Audit trail corrupted after rejected request")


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
