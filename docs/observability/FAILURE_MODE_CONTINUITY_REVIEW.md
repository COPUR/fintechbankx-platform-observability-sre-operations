# Platform Failure Mode and Business Continuity Architecture Review (Idempotency, Audit Trail & Concurrency)

- **Cards**: `PLT-769` (idempotency, follow-up 2), `PLT-776` (audit trail, follow-up 5), `PLT-801` (concurrency, follow-up 11) (`UC-BA-01` / `BA-FS-01` / `BA-F01`)
- **Choreography Reference**: [`docs/README.md`](../README.md)
- **Gherkin Specifications**:
  - [`tests/features/plt-ba/plt_ba_platform_failure_modes_followup_2.feature`](../../tests/features/plt-ba/plt_ba_platform_failure_modes_followup_2.feature)
  - [`tests/features/plt-ba/plt_ba_platform_failure_modes_followup_5.feature`](../../tests/features/plt-ba/plt_ba_platform_failure_modes_followup_5.feature)
  - [`tests/features/plt-ba/plt_ba_platform_failure_modes_followup_11.feature`](../../tests/features/plt-ba/plt_ba_platform_failure_modes_followup_11.feature)
- **Mandate**: Platform business architecture, service objectives, and operational recovery

## Architecture (Hexagonal / Clean Architecture)

Every platform failure mode monitored by Prometheus or Loki alerting rules must link to both **detection evidence** (rule file + alert signal) and **operational recovery evidence** (runbook or resilience drill), with strictly **idempotent** review processing, concurrency-safe **optimistic locking (CAS)** with re-entrant + file-level locking (`threading.RLock` + `fcntl.flock`), and a tamper-evident SHA-256 hash-chained **audit trail** supporting filtered queries, record-to-audit consistency verification, and verifiable exports.

| Layer | Module | Responsibility |
| --- | --- | --- |
| Domain | `src/failure_mode_continuity/domain.py` | Immutable versioned value objects, `ReviewState` transitions, SHA-256 `payload_digest`, hash-chained `ContinuityAuditEntry`, `AuditTrailQuery`, `AuditTrailSnapshot`, `AuditTrailExport`, `verify_audit_entries`, `verify_audit_trail_export`, fail-closed `ConcurrencyConflictError`, `ArchitectureGapError`, `IdempotencyConflictError`, and `AuditTrailIntegrityError` |
| Ports | `src/failure_mode_continuity/ports.py` | `ContinuityEvidencePort`, `IdempotentAuditStorePort` (with `lock`, `current_version`, `commit_atomic_cas`), `ClockPort`, `AuditTrailExporterPort` |
| Application Service | `src/failure_mode_continuity/service.py` | COSMIC FP1 (`process_review`, `process_reviews_concurrent` with optimistic CAS, idempotent replay & conflict guard), FP2 (`validate_review` gap reporting with `0 W`), `verify_audit_chain`, `verify_audit_trail`, `require_valid_audit_trail`, `query_audit_trail`, `export_audit_trail`, `audit_repository` |
| Adapters | `src/failure_mode_continuity/adapters.py` | `RepoContinuityEvidenceAdapter`, `InMemoryIdempotentAuditStore` (`RLock`), `JsonlIdempotentAuditStore` (`RLock` + `fcntl.flock` + atomic `os.replace`), `JsonAuditTrailExporter`, `SystemClock` |
| Config & Logging | `src/failure_mode_continuity/config.py` | Twelve-Factor `ContinuityConfig.from_env()` (`FBX_MAX_CONCURRENCY_WORKERS`, `FBX_AUDIT_EXPORT_PATH`) and stdout JSON-lines `emit_continuity_log` |
| Validation CLI | `scripts/validate/failure_mode_continuity_check.py` | Local and CI concurrent repository-wide failure-mode continuity validator (`--workers`, `--verify-audit-trail`) |

## Local Verification

```bash
python3 -m unittest discover -s tests -v
python3 scripts/validate/failure_mode_continuity_check.py --json-log --workers 4
FBX_AUDIT_EXPORT_PATH=/tmp/continuity-audit-trail.json python3 scripts/validate/failure_mode_continuity_check.py --json-log
python3 scripts/validate/failure_mode_continuity_check.py --verify-audit-trail /tmp/continuity-audit-trail.json
```
