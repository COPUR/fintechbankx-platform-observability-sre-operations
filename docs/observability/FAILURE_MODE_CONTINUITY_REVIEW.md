# Platform Failure Mode and Business Continuity Architecture Review (Idempotency, Audit Trail & Input Validation)

- **Cards**: `PLT-769` (idempotency, follow-up 2), `PLT-776` (audit trail, follow-up 5), `PLT-796` (input validation, follow-up 8) (`UC-BA-01` / `BA-FS-01` / `BA-F01`)
- **Choreography Reference**: [`docs/README.md`](../README.md)
- **Gherkin Specifications**:
  - [`tests/features/plt-ba/plt_ba_platform_failure_modes_followup_2.feature`](../../tests/features/plt-ba/plt_ba_platform_failure_modes_followup_2.feature)
  - [`tests/features/plt-ba/plt_ba_platform_failure_modes_followup_5.feature`](../../tests/features/plt-ba/plt_ba_platform_failure_modes_followup_5.feature)
  - [`tests/features/plt-ba/plt_ba_platform_failure_modes_followup_8.feature`](../../tests/features/plt-ba/plt_ba_platform_failure_modes_followup_8.feature)
- **Mandate**: Platform business architecture, service objectives, and operational recovery

## Architecture (Hexagonal / Clean Architecture)

Every platform failure mode monitored by Prometheus or Loki alerting rules must link to both **detection evidence** (rule file + alert signal) and **operational recovery evidence** (runbook or resilience drill), with strict fail-closed **input validation** (allow-listed schema, type guards rejecting boolean RTOs, control-character and length bounds, path confinement, role-only anonymity), strictly **idempotent** review processing, and a tamper-evident SHA-256 hash-chained **audit trail** supporting filtered queries, record-to-audit consistency verification, and verifiable exports.

| Layer | Module | Responsibility |
| --- | --- | --- |
| Domain | `src/failure_mode_continuity/domain.py` | Immutable value objects, `ReviewState` transitions, SHA-256 `payload_digest`, hash-chained `ContinuityAuditEntry`, `AuditTrailQuery`, `AuditTrailSnapshot`, `AuditTrailExport`, `verify_audit_entries`, `verify_audit_trail_export`, strict boundary parser `parse_review_request` & `validate_review_request_input`, fail-closed `InputValidationError`, `ArchitectureGapError`, `IdempotencyConflictError`, and `AuditTrailIntegrityError` |
| Ports | `src/failure_mode_continuity/ports.py` | `ContinuityEvidencePort`, `IdempotentAuditStorePort`, `ClockPort`, `AuditTrailExporterPort` |
| Application Service | `src/failure_mode_continuity/service.py` | COSMIC FP1 (`process_review`, `process_raw_review_payload` with idempotent replay & conflict guard), FP2 (`validate_review`, `validate_raw_review_payload` gap reporting with `0 W`), `verify_audit_chain`, `verify_audit_trail`, `require_valid_audit_trail`, `query_audit_trail`, `export_audit_trail`, `audit_repository` |
| Adapters | `src/failure_mode_continuity/adapters.py` | `RepoContinuityEvidenceAdapter`, `InMemoryIdempotentAuditStore`, `JsonlIdempotentAuditStore`, `JsonAuditTrailExporter` (atomic temp-file + `fsync` + `os.replace`), `SystemClock` |
| Config & Logging | `src/failure_mode_continuity/config.py` | Twelve-Factor `ContinuityConfig.from_env()` (with strict env validation for `FBX_DEFAULT_RTO_SECONDS`, `FBX_MAX_RTO_SECONDS`, `FBX_STRICT_ANONYMITY`, and `FBX_AUDIT_EXPORT_PATH`) and stdout JSON-lines `emit_continuity_log` |
| Validation CLI | `scripts/validate/failure_mode_continuity_check.py` | Local and CI repository-wide failure-mode continuity validator, `--verify-audit-trail` verifier, and `--validate-request` fail-closed payload validator |

## Local Verification

```bash
python3 -m unittest discover -s tests -v
python3 scripts/validate/failure_mode_continuity_check.py --json-log
FBX_AUDIT_EXPORT_PATH=/tmp/continuity-audit-trail.json python3 scripts/validate/failure_mode_continuity_check.py --json-log
python3 scripts/validate/failure_mode_continuity_check.py --verify-audit-trail /tmp/continuity-audit-trail.json
python3 scripts/validate/failure_mode_continuity_check.py --validate-request /path/to/request.json
```
