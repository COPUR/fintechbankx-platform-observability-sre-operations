# Platform Observability Requirements Traceability (Idempotency)

- **Card**: `PLT-771` (`UC-BA-01` / `BA-FS-01` / `BA-F01`)
- **Choreography Reference**: [`docs/README.md`](../README.md)
- **Gherkin Specification**: [`tests/features/plt-ba/plt_ba_observability_traceability_followup_3.feature`](../../tests/features/plt-ba/plt_ba_observability_traceability_followup_3.feature)
- **Mandate**: Platform business architecture, service objectives, and operational recovery

## Architecture (Hexagonal / Clean Architecture)

Every platform observability requirement (Sloth SLO definitions, Prometheus alerting rules, and Loki alerting rules) must trace end-to-end from **requirement specification** to **telemetry implementation & signal** and **operational verification evidence** (runbooks), with strictly **idempotent** processing and tamper-evident SHA-256 hash-chained audit records.

| Layer | Module | Responsibility |
| --- | --- | --- |
| Domain | `src/observability_traceability/domain.py` | Immutable value objects, `TraceabilityState` transitions, SHA-256 `payload_digest`, hash-chained `TraceabilityAuditEntry`, fail-closed `TraceabilityGapError` and `IdempotencyConflictError` |
| Ports | `src/observability_traceability/ports.py` | `TraceabilityEvidencePort`, `IdempotentTraceabilityStorePort`, `ClockPort` |
| Application Service | `src/observability_traceability/service.py` | COSMIC FP1 (`process_traceability` with idempotent replay & conflict guard), FP2 (`validate_traceability` gap reporting with `0 W`), `verify_audit_chain`, `audit_repository` |
| Adapters | `src/observability_traceability/adapters.py` | `RepoTraceabilityEvidenceAdapter`, `InMemoryIdempotentTraceabilityStore`, `JsonlIdempotentTraceabilityStore` (atomic temp-file + `fsync` + `os.replace`), `SystemClock` |
| Config & Logging | `src/observability_traceability/config.py` | Twelve-Factor `TraceabilityConfig.from_env()` and stdout JSON-lines `emit_traceability_log` |
| Validation CLI | `scripts/validate/observability_traceability_check.py` | Local and CI repository-wide observability traceability validator |

## Local Verification

```bash
python3 -m unittest discover -s tests -v
python3 scripts/validate/observability_traceability_check.py --json-log
```
