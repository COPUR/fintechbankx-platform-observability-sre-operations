# Platform Observability Requirements Traceability, Audit Trail, and Input Validation

- **Cards**: `PLT-780` (audit trail, follow-up 6), `PLT-797` (input validation, follow-up 9) (`UC-BA-01` / `BA-FS-01` / `BA-F01`)
- **Choreography Reference**: [`docs/README.md`](../README.md)
- **Gherkin Specifications**:
  - [`tests/features/plt-ba/plt_ba_observability_traceability_followup_6.feature`](../../tests/features/plt-ba/plt_ba_observability_traceability_followup_6.feature)
  - [`tests/features/plt-ba/plt_ba_observability_traceability_followup_9.feature`](../../tests/features/plt-ba/plt_ba_observability_traceability_followup_9.feature)
- **Mandate**: Platform business architecture, service objectives, and operational recovery

## Architecture (Hexagonal / Clean Architecture)

Every platform observability requirement (SLO specification, Prometheus alert/recording rule, Loki alert rule, Grafana dashboard) must be traceable to a repository source artifact, a measurable indicator, and—where operational recovery applies—a runbook, guarded by strict fail-closed **input validation** (allow-listed schema, type/length/control-character guards, path confinement, and role-only anonymity).

| Layer | Module | Responsibility |
| --- | --- | --- |
| Domain | `src/observability_traceability/domain.py` | Immutable value objects, state transitions (`DRAFT -> VALIDATED -> RECORDED`, `DRAFT -> REJECTED`), SHA-256 hash-chained `AuditEntry`, path-confinement and role-only anonymity guards, strict boundary parser `parse_traceability_request` & `validate_traceability_request_input`, fail-closed `TraceabilityInputError` and `TraceabilityValidationError` |
| Ports | `src/observability_traceability/ports.py` | `EvidenceRepositoryPort`, `AuditStorePort`, `ClockPort` |
| Application Service | `src/observability_traceability/service.py` | COSMIC FP1 (`process_request`, `process_raw_request_payload` atomic read-validate-record with idempotency), FP2 (`validate_request`, `validate_raw_request_payload` missing evidence report with `0 W`), `verify_audit_chain`, and `audit_repository` |
| Adapters | `src/observability_traceability/adapters.py` | `RepoEvidenceAdapter` (repo-confined SLO/Prometheus/Loki/Grafana evidence reader), `InMemoryAuditStore`, `JsonlAuditStore` (atomic temp-file + `fsync` + `os.replace`), `SystemClock` |
| Configuration & Logging | `src/observability_traceability/config.py` | Twelve-Factor environment configuration (`TraceabilityConfig.from_env` with strict boolean validation) and JSON-lines stdout event logging (`emit_audit_log`) |
| Validation CLI | `scripts/validate/observability_traceability_check.py` | Local and CI repository-wide traceability validator and `--validate-request` fail-closed payload validator |

## Functional Processes (COSMIC / ISO 19761)

1. **FP1 — Read and record architecture evidence (`5 CFP`: `1 E + 2 R + 1 W + 1 X`)**:
   Reads the declared choreography reference and source artifact, verifies the indicator and optional runbook exist, checks idempotency against the audit store, validates state transition invariants, and atomically records the `RequirementTrace` together with a SHA-256 hash-chained `AuditEntry`.
2. **FP2 — Report missing architecture evidence (`3 CFP`: `1 E + 1 R + 0 W + 1 X`)**:
   Fails closed when a requirement lacks a valid `source`, `indicator`, `choreography_ref`, or `runbook_ref`, or violates schema/type/length/control-character/path/anonymity rules, returning a structured error or `IncompleteRequirementReport` with zero state writes and zero corruption of existing audit history.

## Environment Variables (Twelve-Factor III)

| Variable | Default | Purpose |
| --- | --- | --- |
| `FBX_REPO_ROOT` | `.` | Repository root for evidence discovery |
| `FBX_CHOREOGRAPHY_REF` | `docs/README.md` | Repo-relative choreography reference |
| `FBX_AUDIT_STORE_PATH` | *(unset: in-memory)* | Optional JSONL file path for persisted audit trail |
| `FBX_CARD_ID` | `PLT-797` | Delivery card identifier recorded in audit entries |
| `FBX_USE_CASE_ID` | `UC-BA-01` | Use-case identifier |
| `FBX_FEATURE_SET_ID` | `BA-FS-01` | Feature-set identifier |
| `FBX_FEATURE_ID` | `BA-F01` | Feature identifier |
| `FBX_ACTOR_ROLE` | `owner` | Canonical role identifier (no personal identifiers) |
| `FBX_STRICT_ANONYMITY` | `true` | Enforce role-only actor anonymity |

## Local Verification

```bash
python3 -m unittest discover -s tests -v
python3 scripts/validate/observability_traceability_check.py --json-log
python3 scripts/validate/observability_traceability_check.py --validate-request /path/to/request.json
```
