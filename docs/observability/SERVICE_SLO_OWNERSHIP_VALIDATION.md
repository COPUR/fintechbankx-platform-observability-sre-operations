# Platform Service Objective Ownership and Recovery Documentation (Input Validation)

- **Card**: `PLT-793` (`UC-BA-01` / `BA-FS-01` / `BA-F01`)
- **Choreography Reference**: [`docs/README.md`](../README.md)
- **Gherkin Specification**: [`tests/features/plt-ba/plt_ba_service_slo_ownership_followup_7.feature`](../../tests/features/plt-ba/plt_ba_service_slo_ownership_followup_7.feature)
- **Mandate**: Platform business architecture, service objectives, and operational recovery

## Architecture (Hexagonal / Clean Architecture)

Every service SLO specification in `slo/*.yaml` must pass strict fail-closed **input validation** verifying canonical `service_id`, `namespace`, role-only `owner` (strict anonymity), `slo_name`, objective target in `(0, 100]`, rolling window in `[1, 365]` days, repo-confined paths, specification alignment, and recovery runbook completeness (`Diagnose`, `Mitigate`, `Escalate`), with tamper-evident SHA-256 hash-chained audit records.

| Layer | Module | Responsibility |
| --- | --- | --- |
| Domain | `src/service_slo_ownership/domain.py` | Immutable value objects, `OwnershipReviewState` transitions, pure input validators, hash-chained `OwnershipAuditEntry`, fail-closed `InputValidationError` |
| Ports | `src/service_slo_ownership/ports.py` | `SloEvidencePort`, `OwnershipAuditStorePort`, `ClockPort` |
| Application Service | `src/service_slo_ownership/service.py` | `validate_input` (0 state writes), `register_slo_ownership` (atomic fail-closed commit), `verify_audit_chain`, `audit_repository` |
| Adapters | `src/service_slo_ownership/adapters.py` | `RepoSloEvidenceAdapter`, `InMemoryOwnershipAuditStore`, `JsonlOwnershipAuditStore` (atomic temp-file + `fsync` + `os.replace`), `SystemClock` |
| Config & Logging | `src/service_slo_ownership/config.py` | Twelve-Factor `SloOwnershipConfig.from_env()` and stdout JSON-lines `emit_ownership_log` |
| Validation CLI | `scripts/validate/service_slo_ownership_check.py` | Local and CI repository-wide service SLO ownership & recovery validator |

## Local Verification

```bash
python3 -m unittest discover -s tests -v
python3 scripts/validate/service_slo_ownership_check.py --json-log
```
