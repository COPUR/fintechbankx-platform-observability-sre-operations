# Platform Service Objective Ownership and Recovery Documentation (Audit Trail)

- **Card**: `PLT-774` (`UC-BA-01` / `BA-FS-01` / `BA-F01`)
- **Choreography Reference**: [`docs/README.md`](../README.md)
- **Gherkin Specification**: [`tests/features/plt-ba/plt_ba_service_slo_ownership_followup_4.feature`](../../tests/features/plt-ba/plt_ba_service_slo_ownership_followup_4.feature)
- **Mandate**: Platform business architecture, service objectives, and operational recovery

## Architecture (Hexagonal / Clean Architecture)

Every service objective declared under `slo/*.yaml` must declare a canonical role-only owner (`labels.owner`), link to a generated Prometheus burn-rate rule under `prometheus/rules/generated/`, and reference a complete recovery runbook (`## Diagnose`, `## Mitigate`, `## Escalate`) under `docs/runbooks/`. Every verified ownership record is appended atomically to a tamper-evident SHA-256 hash-chained audit trail.

| Layer | Module | Responsibility |
| --- | --- | --- |
| Domain | `src/service_slo_ownership/domain.py` | Immutable value objects, `OwnershipAuditState` transitions, SHA-256 hash-chained `SloOwnershipAuditEntry`, fail-closed `SloOwnershipValidationError` |
| Ports | `src/service_slo_ownership/ports.py` | `SloEvidencePort`, `SloOwnershipAuditStorePort`, `ClockPort` |
| Application Service | `src/service_slo_ownership/service.py` | `validate_request` (zero writes), `record_ownership` (atomic append), `verify_audit_trail`, `query_audit_trail`, `audit_repository` |
| Adapters | `src/service_slo_ownership/adapters.py` | `RepoSloEvidenceAdapter`, `InMemorySloOwnershipAuditStore`, `JsonlSloOwnershipAuditStore` (atomic temp-file + `fsync` + `os.replace`), `SystemClock` |
| Config & Logging | `src/service_slo_ownership/config.py` | Twelve-Factor `SloOwnershipConfig.from_env()` and stdout JSON-lines `emit_slo_audit_log` |
| Validation CLI | `scripts/validate/service_slo_ownership_check.py` | Local and CI repository-wide service SLO ownership & recovery audit trail validator |

## Local Verification

```bash
python3 -m unittest discover -s tests -v
python3 scripts/validate/service_slo_ownership_check.py --json-log
```
