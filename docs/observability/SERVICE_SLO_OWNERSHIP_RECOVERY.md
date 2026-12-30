# Platform Service Objective Ownership and Recovery Documentation (Concurrency)

- **Card**: `PLT-798` (`UC-BA-01` / `BA-FS-01` / `BA-F01`)
- **Choreography Reference**: [`docs/README.md`](../README.md)
- **Gherkin Specification**: [`tests/features/plt-ba/plt_ba_service_slo_ownership_followup_10.feature`](../../tests/features/plt-ba/plt_ba_service_slo_ownership_followup_10.feature)
- **Mandate**: Platform business architecture, service objectives, and operational recovery

## Architecture (Hexagonal / Clean Architecture)

Every service objective declared under `slo/*.yaml` must declare a canonical squad owner (`labels.owner`) and a valid recovery runbook (`docs/runbooks/*.md`). Concurrent updates to ownership records are serialized safely with re-entrant locking, optimistic concurrency control (`expected_version` compare-and-swap), cross-process file locking (`fcntl.flock` + atomic temp-file replacement), idempotent replay, and a tamper-evident SHA-256 hash-chained audit trail.

| Layer | Module | Responsibility |
| --- | --- | --- |
| Domain | `src/service_slo_ownership/domain.py` | Immutable versioned `SloOwnershipRecord`, `OwnershipState` transitions, SHA-256 `SloOwnershipAuditEntry`, path-confinement & role-only anonymity guards, fail-closed `ConcurrencyConflictError`, `IdempotencyConflictError`, and `SloArchitectureGapError` |
| Ports | `src/service_slo_ownership/ports.py` | `SloEvidencePort`, `ConcurrentOwnershipStorePort`, `ClockPort` |
| Application Service | `src/service_slo_ownership/service.py` | COSMIC FP1 (`process_ownership`, `process_batch_concurrent` with optimistic CAS & idempotency), FP2 (`validate_ownership` gap reporting with `0 W`), `verify_audit_chain`, `audit_repository` |
| Adapters | `src/service_slo_ownership/adapters.py` | `RepoSloEvidenceAdapter`, `ThreadSafeInMemoryOwnershipStore` (`threading.RLock`), `JsonlConcurrentOwnershipStore` (`RLock` + `fcntl.flock` + atomic `os.replace`), `SystemClock` |
| Config & Logging | `src/service_slo_ownership/config.py` | Twelve-Factor `SloOwnershipConfig.from_env()` (`FBX_MAX_CONCURRENCY_WORKERS`, `FBX_STRICT_ANONYMITY`) and stdout JSON-lines `emit_slo_ownership_log` |
| Validation CLI | `scripts/validate/service_slo_ownership_check.py` | Local and CI concurrent repository-wide SLO ownership & recovery validator |

## Local Verification

```bash
python3 -m unittest discover -s tests -v
python3 scripts/validate/service_slo_ownership_check.py --json-log --workers 4
```
