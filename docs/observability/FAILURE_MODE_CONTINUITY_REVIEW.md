# Platform Failure Mode and Business Continuity Architecture Review (Idempotency)

- **Card**: `PLT-769` (`UC-BA-01` / `BA-FS-01` / `BA-F01`)
- **Choreography Reference**: [`docs/README.md`](../README.md)
- **Gherkin Specification**: [`tests/features/plt-ba/plt_ba_platform_failure_modes_followup_2.feature`](../../tests/features/plt-ba/plt_ba_platform_failure_modes_followup_2.feature)
- **Mandate**: Platform business architecture, service objectives, and operational recovery

## Architecture (Hexagonal / Clean Architecture)

Every platform failure mode monitored by Prometheus or Loki alerting rules must link to both **detection evidence** (rule file + alert signal) and **operational recovery evidence** (runbook or resilience drill), with strictly **idempotent** review processing and tamper-evident SHA-256 hash-chained audit records.

| Layer | Module | Responsibility |
| --- | --- | --- |
| Domain | `src/failure_mode_continuity/domain.py` | Immutable value objects, `ReviewState` transitions, SHA-256 `payload_digest`, hash-chained `ContinuityAuditEntry`, fail-closed `ArchitectureGapError` and `IdempotencyConflictError` |
| Ports | `src/failure_mode_continuity/ports.py` | `ContinuityEvidencePort`, `IdempotentAuditStorePort`, `ClockPort` |
| Application Service | `src/failure_mode_continuity/service.py` | COSMIC FP1 (`process_review` with idempotent replay & conflict guard), FP2 (`validate_review` gap reporting with `0 W`), `verify_audit_chain`, `audit_repository` |
| Adapters | `src/failure_mode_continuity/adapters.py` | `RepoContinuityEvidenceAdapter`, `InMemoryIdempotentAuditStore`, `JsonlIdempotentAuditStore` (atomic temp-file + `fsync` + `os.replace`), `SystemClock` |
| Config & Logging | `src/failure_mode_continuity/config.py` | Twelve-Factor `ContinuityConfig.from_env()` and stdout JSON-lines `emit_continuity_log` |
| Validation CLI | `scripts/validate/failure_mode_continuity_check.py` | Local and CI repository-wide failure-mode continuity validator |

## Local Verification

```bash
python3 -m unittest discover -s tests -v
python3 scripts/validate/failure_mode_continuity_check.py --json-log
```
