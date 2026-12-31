# Platform Observability Requirements Traceability, Audit Trail, and Concurrency

- **Cards**: `PLT-780` (audit trail, follow-up 6), `PLT-804` (concurrency, follow-up 12) (`UC-BA-01` / `BA-FS-01` / `BA-F01`)
- **Choreography Reference**: [`docs/README.md`](../README.md)
- **Gherkin Specifications**:
  - [`tests/features/plt-ba/plt_ba_observability_traceability_followup_6.feature`](../../tests/features/plt-ba/plt_ba_observability_traceability_followup_6.feature)
  - [`tests/features/plt-ba/plt_ba_observability_traceability_followup_12.feature`](../../tests/features/plt-ba/plt_ba_observability_traceability_followup_12.feature)
- **Mandate**: Platform business architecture, service objectives, and operational recovery

## Architecture (Hexagonal / Clean Architecture)

Every platform observability requirement (SLO specification, Prometheus alert/recording rule, Loki alert rule, Grafana dashboard) must be traceable to a repository source artifact, a measurable indicator, and—where operational recovery applies—a runbook, with concurrency-safe **optimistic locking (CAS)** (`expected_version`), re-entrant + file-level locking (`threading.RLock` + `fcntl.flock`), and a tamper-evident SHA-256 hash-chained audit trail.

| Layer | Module | Responsibility |
| --- | --- | --- |
| Domain | `src/observability_traceability/domain.py` | Immutable versioned value objects, state transitions (`DRAFT -> VALIDATED -> RECORDED`, `DRAFT -> REJECTED`), SHA-256 hash-chained `AuditEntry`, path-confinement and role-only anonymity guards, fail-closed `TraceabilityConcurrencyError` and `TraceabilityValidationError` |
| Ports | `src/observability_traceability/ports.py` | `EvidenceRepositoryPort`, `AuditStorePort` (with `lock`, `current_version`, `commit_atomic_cas`), `ClockPort` |
| Application Service | `src/observability_traceability/service.py` | COSMIC FP1 (`process_request`, `process_requests_concurrent` atomic read-validate-record with optimistic CAS & idempotency), FP2 (`validate_request` missing evidence report with `0 W`), `verify_audit_chain`, and `audit_repository` |
| Adapters | `src/observability_traceability/adapters.py` | `RepoEvidenceAdapter`, `InMemoryAuditStore` (`RLock`), `JsonlAuditStore` (`RLock` + `fcntl.flock` + atomic temp-file + `fsync` + `os.replace`), `SystemClock` |
| Configuration & Logging | `src/observability_traceability/config.py` | Twelve-Factor environment configuration (`TraceabilityConfig.from_env` with `FBX_MAX_CONCURRENCY_WORKERS`) and JSON-lines stdout event logging (`emit_audit_log`) |
| Validation CLI | `scripts/validate/observability_traceability_check.py` | Local and CI concurrent repository-wide traceability validator (`--workers`, `--json-log`) |

## Functional Processes (COSMIC / ISO 19761)

1. **FP1 — Read and record architecture evidence (`5 CFP`: `1 E + 2 R + 1 W + 1 X`)**:
   Reads the declared choreography reference and source artifact, verifies the indicator and optional runbook exist, checks idempotency and optimistic version CAS under mutual exclusion, validates state transition invariants, and atomically records the versioned `RequirementTrace` together with a SHA-256 hash-chained `AuditEntry`.
2. **FP2 — Report missing architecture evidence (`3 CFP`: `1 E + 1 R + 0 W + 1 X`)**:
   Fails closed when a requirement lacks a valid `source`, `indicator`, `choreography_ref`, or `runbook_ref`, or violates path safety or role-only anonymity, returning an `IncompleteRequirementReport` with zero state writes and zero corruption of existing audit history.

## Environment Variables (Twelve-Factor III)

| Variable | Default | Purpose |
| --- | --- | --- |
| `FBX_REPO_ROOT` | `.` | Repository root for evidence discovery |
| `FBX_CHOREOGRAPHY_REF` | `docs/README.md` | Repo-relative choreography reference |
| `FBX_AUDIT_STORE_PATH` | *(unset: in-memory)* | Optional JSONL file path for persisted audit trail |
| `FBX_CARD_ID` | `PLT-804` | Delivery card identifier recorded in audit entries |
| `FBX_USE_CASE_ID` | `UC-BA-01` | Use-case identifier |
| `FBX_FEATURE_SET_ID` | `BA-FS-01` | Feature-set identifier |
| `FBX_FEATURE_ID` | `BA-F01` | Feature identifier |
| `FBX_ACTOR_ROLE` | `owner` | Canonical role identifier (no personal identifiers) |
| `FBX_MAX_CONCURRENCY_WORKERS` | `4` | Maximum concurrent audit worker threads |
| `FBX_STRICT_ANONYMITY` | `true` | Enforce role-only actor anonymity |

## Local Verification

```bash
python3 -m unittest discover -s tests -v
python3 scripts/validate/observability_traceability_check.py --json-log --workers 4
```
