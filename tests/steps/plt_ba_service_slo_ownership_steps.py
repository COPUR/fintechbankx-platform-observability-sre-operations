"""Executable Gherkin step definitions for PLT-798 service SLO ownership & concurrency."""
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
    """Mutable per-scenario execution context for PLT-798 Gherkin steps."""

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
        RepoSloEvidenceAdapter,
        SystemClock,
        ThreadSafeInMemoryOwnershipStore,
    )
    from service_slo_ownership.domain import (
        ConcurrencyConflictError,
        SloArchitectureGapError,
        SloOwnershipRequest,
    )
    from service_slo_ownership.service import ServiceSloOwnershipService

    return {
        "RepoSloEvidenceAdapter": RepoSloEvidenceAdapter,
        "SystemClock": SystemClock,
        "ThreadSafeInMemoryOwnershipStore": ThreadSafeInMemoryOwnershipStore,
        "ConcurrencyConflictError": ConcurrencyConflictError,
        "SloArchitectureGapError": SloArchitectureGapError,
        "SloOwnershipRequest": SloOwnershipRequest,
        "ServiceSloOwnershipService": ServiceSloOwnershipService,
    }


def _build_service(ctx: ScenarioContext) -> None:
    rt = _load_runtime()
    ctx.store = rt["ThreadSafeInMemoryOwnershipStore"]()
    ctx.service = rt["ServiceSloOwnershipService"](
        evidence_repo=rt["RepoSloEvidenceAdapter"](ctx.repo_root),
        ownership_store=ctx.store,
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
    ctx.request = rt["SloOwnershipRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        service_id="svc-acc-accounts-ledger",
        slo_name="requests-availability",
        objective_target=99.9,
        choreography_ref=ctx.choreography_ref,
        slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
        owner_role="corebanking-squad",
        recovery_runbook_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
        actor_role="owner",
        idempotency_key="slo-step-001",
        expected_version=0,
    )
    ctx.outcome = ctx.service.process_ownership(ctx.request)


def step_then_atomic_auditable_outcome(ctx: ScenarioContext) -> None:
    if ctx.outcome is None:
        raise AssertionError("Expected recorded SloOwnershipOutcome, got None")
    if ctx.outcome.record.version != 1:
        raise AssertionError(f"Expected version 1, got {ctx.outcome.record.version}")
    if ctx.outcome.record.state.value != "RECORDED":
        raise AssertionError(f"Expected RECORDED state, got {ctx.outcome.record.state}")
    if len(ctx.store.list_records()) != ctx.before_record_count + 1:
        raise AssertionError("Store did not persist exactly one atomic record")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count + 1:
        raise AssertionError("Audit log did not append exactly one entry")
    verification = ctx.service.verify_audit_chain()
    if not verification.valid or verification.entry_count != 1:
        raise AssertionError(f"Audit chain verification failed: {verification}")


def step_then_concurrent_updates_serialize_safely(ctx: ScenarioContext, card_id: str) -> None:
    rt = _load_runtime()
    concurrent_requests = [
        rt["SloOwnershipRequest"](
            card_id=card_id,
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            service_id="svc-acc-accounts-ledger",
            slo_name="requests-latency",
            objective_target=99.0,
            choreography_ref=ctx.choreography_ref,
            slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
            owner_role="corebanking-squad",
            recovery_runbook_ref="docs/runbooks/SLOLatencyBudgetBurn.md",
            actor_role="owner",
            idempotency_key="slo-conc-001",
            expected_version=0,
        ),
        rt["SloOwnershipRequest"](
            card_id=card_id,
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            service_id="svc-cmp-evidence",
            slo_name="requests-availability",
            objective_target=99.9,
            choreography_ref=ctx.choreography_ref,
            slo_spec_ref="slo/svc-cmp-evidence.yaml",
            owner_role="compliance-squad",
            recovery_runbook_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
            actor_role="owner",
            idempotency_key="slo-conc-002",
            expected_version=0,
        ),
        rt["SloOwnershipRequest"](
            card_id=card_id,
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            service_id="svc-acc-accounts-ledger",
            slo_name="requests-availability",
            objective_target=99.95,
            choreography_ref=ctx.choreography_ref,
            slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
            owner_role="corebanking-squad",
            recovery_runbook_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
            actor_role="owner",
            idempotency_key="slo-conc-003",
            expected_version=1,
        ),
    ]
    outcomes = ctx.service.process_batch_concurrent(concurrent_requests, max_workers=3)
    if len(outcomes) != 3:
        raise AssertionError(f"Expected 3 concurrent outcomes, got {len(outcomes)}")
    if ctx.store.current_version("svc-acc-accounts-ledger:requests-availability") != 2:
        raise AssertionError("Expected optimistic version bump to 2")
    verification = ctx.service.verify_audit_chain()
    if not verification.valid or verification.entry_count != 4:
        raise AssertionError(f"Audit chain invalid after concurrent updates: {verification}")


def step_given_malformed_request(ctx: ScenarioContext, card_id: str) -> None:
    rt = _load_runtime()
    _build_service(ctx)
    baseline = rt["SloOwnershipRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        service_id="svc-acc-accounts-ledger",
        slo_name="requests-availability",
        objective_target=99.9,
        choreography_ref="docs/README.md",
        slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
        owner_role="corebanking-squad",
        recovery_runbook_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
        actor_role="owner",
        idempotency_key="slo-base-001",
        expected_version=0,
    )
    ctx.service.process_ownership(baseline)
    ctx.before_record_count = len(ctx.store.list_records())
    ctx.before_audit_count = len(ctx.store.list_audit_entries())
    ctx.before_chain_head = ctx.store.head_hash()

    ctx.request = rt["SloOwnershipRequest"](
        card_id=card_id,
        use_case_id="UC-BA-01",
        feature_set_id="BA-FS-01",
        feature_id="BA-F01",
        service_id="svc-acc-accounts-ledger",
        slo_name="requests-latency",
        objective_target=99.0,
        choreography_ref="docs/README.md",
        slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
        owner_role="",
        recovery_runbook_ref="",
        actor_role="owner",
        idempotency_key="slo-bad-001",
        expected_version=0,
    )


def step_when_domain_validates_request(ctx: ScenarioContext) -> None:
    rt = _load_runtime()
    try:
        ctx.outcome = ctx.service.process_ownership(ctx.request)
    except rt["SloArchitectureGapError"] as exc:
        ctx.error = exc


def step_then_fails_closed_zero_corruption(ctx: ScenarioContext) -> None:
    if ctx.error is None:
        raise AssertionError("Expected SloArchitectureGapError for missing owner/runbook")
    if ctx.outcome is not None:
        raise AssertionError("Malformed request must not record an outcome")
    codes = {issue.code for issue in ctx.error.report.issues}
    if "MISSING_OWNER" not in codes or "MISSING_RECOVERY_RUNBOOK" not in codes:
        raise AssertionError(f"Expected MISSING_OWNER and MISSING_RECOVERY_RUNBOOK, got {codes}")
    if len(ctx.store.list_records()) != ctx.before_record_count:
        raise AssertionError("Records mutated on failed validation")
    if len(ctx.store.list_audit_entries()) != ctx.before_audit_count:
        raise AssertionError("Audit log mutated on failed validation")
    if ctx.store.head_hash() != ctx.before_chain_head:
        raise AssertionError("Audit chain head changed on failed validation")


def step_then_stale_concurrent_update_rejected(ctx: ScenarioContext) -> None:
    rt = _load_runtime()
    # Two competing workers attempt version 1 -> 2 simultaneously; only one wins, the stale one fails closed.
    competing = [
        rt["SloOwnershipRequest"](
            card_id=ctx.request.card_id,
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            service_id="svc-acc-accounts-ledger",
            slo_name="requests-availability",
            objective_target=99.91 + idx * 0.01,
            choreography_ref="docs/README.md",
            slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
            owner_role="corebanking-squad",
            recovery_runbook_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
            actor_role="owner",
            idempotency_key=f"slo-race-{idx}",
            expected_version=1,
        )
        for idx in range(2)
    ]
    successes = 0
    conflicts = 0

    def _run(req: Any) -> str:
        try:
            ctx.service.process_ownership(req)
            return "ok"
        except rt["ConcurrencyConflictError"]:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_run, competing))
    successes = results.count("ok")
    conflicts = results.count("conflict")
    if successes != 1 or conflicts != 1:
        raise AssertionError(
            f"Expected exactly 1 winner and 1 ConcurrencyConflictError, got {results}"
        )
    if ctx.store.current_version("svc-acc-accounts-ledger:requests-availability") != 2:
        raise AssertionError("Expected version 2 after single winner")
    if not ctx.service.verify_audit_chain().valid:
        raise AssertionError("Audit chain corrupted after concurrent conflict")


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
            r'^concurrent updates for "([^"]+)" serialize safely with optimistic version control and an intact audit hash chain$'
        ),
        step_then_concurrent_updates_serialize_safely,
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
        re.compile(r"^a stale-version concurrent update is rejected fail-closed with zero state corruption$"),
        step_then_stale_concurrent_update_rejected,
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
