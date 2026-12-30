#!/usr/bin/env python3
"""Validate platform failure mode and business continuity review, audit trail & input validation (PLT-769 / PLT-776 / PLT-796).

Reads configuration from environment variables (Twelve-Factor III):
  FBX_REPO_ROOT           Repository root directory (default: .)
  FBX_CHOREOGRAPHY_REF    Choreography reference path (default: docs/README.md)
  FBX_AUDIT_STORE_PATH    Optional JSONL audit store path (in-memory if unset)
  FBX_AUDIT_EXPORT_PATH   Optional JSON audit trail export path
  FBX_CARD_ID             Card identifier (default: PLT-796)
  FBX_ACTOR_ROLE          Canonical role identifier (default: owner)
  FBX_DEFAULT_RTO_SECONDS Default RTO target in seconds (default: 900)
  FBX_MAX_RTO_SECONDS     Maximum allowed RTO in seconds (default: 2592000)
  FBX_STRICT_ANONYMITY    Enforce role-only anonymity (default: true)
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from failure_mode_continuity.adapters import (
    InMemoryIdempotentAuditStore,
    JsonAuditTrailExporter,
    JsonlIdempotentAuditStore,
    RepoContinuityEvidenceAdapter,
    SystemClock,
)
from failure_mode_continuity.config import ContinuityConfig, emit_continuity_log
from failure_mode_continuity.domain import InputValidationError, verify_audit_trail_export
from failure_mode_continuity.service import FailureModeContinuityService


def _validate_request_file(
    request_file: pathlib.Path, *, service: FailureModeContinuityService
) -> int:
    if not request_file.is_file():
        print(f"input-validation: FAIL file not found: {request_file}", file=sys.stderr)
        return 1
    try:
        payload = json.loads(request_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"input-validation: FAIL invalid JSON: {exc}", file=sys.stderr)
        return 1

    try:
        report = service.validate_raw_review_payload(payload)
    except InputValidationError as exc:
        for issue in exc.report.issues:
            print(
                f"input-validation: FAIL {issue.field}: {issue.code} ({issue.message})",
                file=sys.stderr,
            )
        return 1

    if not report.complete:
        for gap in report.issues:
            print(
                f"input-validation: FAIL {gap.field}: {gap.code} ({gap.message})",
                file=sys.stderr,
            )
        return 1

    print(
        f"input-validation: OK {report.failure_mode_id} "
        f"(detection={report.detection_ref}, recovery={report.recovery_ref})"
    )
    return 0


def _verify_export_file(export_file: pathlib.Path, *, strict_anonymity: bool) -> int:
    if not export_file.is_file():
        print(f"audit-trail-verify: FAIL file not found: {export_file}", file=sys.stderr)
        return 1
    try:
        payload = json.loads(export_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"audit-trail-verify: FAIL invalid JSON: {exc}", file=sys.stderr)
        return 1

    verification = verify_audit_trail_export(payload, strict_anonymity=strict_anonymity)
    if not verification.valid:
        for err in verification.errors:
            print(f"audit-trail-verify: FAIL {err}", file=sys.stderr)
        return 1

    print(
        f"audit-trail-verify: OK {verification.entry_count} entries verified "
        f"(chain_head={verification.head_hash[:12]})"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json-log",
        action="store_true",
        help="Emit structured JSON summary to stdout",
    )
    parser.add_argument(
        "--verify-audit-trail",
        type=pathlib.Path,
        default=None,
        help="Verify a serialized audit trail export JSON file fail-closed",
    )
    parser.add_argument(
        "--validate-request",
        type=pathlib.Path,
        default=None,
        help="Validate a JSON failure-mode continuity review request fail-closed (0 writes)",
    )
    args = parser.parse_args(argv)

    try:
        cfg = ContinuityConfig.from_env()
    except InputValidationError as exc:
        for issue in exc.report.issues:
            print(
                f"continuity-config: FAIL {issue.field}: {issue.code} ({issue.message})",
                file=sys.stderr,
            )
        return 1

    if args.verify_audit_trail is not None:
        return _verify_export_file(
            args.verify_audit_trail, strict_anonymity=cfg.strict_anonymity
        )

    store = (
        JsonlIdempotentAuditStore(cfg.audit_store_path)
        if cfg.audit_store_path is not None
        else InMemoryIdempotentAuditStore()
    )
    service = FailureModeContinuityService(
        evidence_repo=RepoContinuityEvidenceAdapter(cfg.repo_root),
        audit_store=store,
        clock=SystemClock(),
        strict_anonymity=cfg.strict_anonymity,
        max_rto_seconds=cfg.max_rto_seconds,
    )
    if args.validate_request is not None:
        return _validate_request_file(args.validate_request, service=service)
    summary = service.audit_repository(
        card_id=cfg.card_id,
        use_case_id=cfg.use_case_id,
        feature_set_id=cfg.feature_set_id,
        feature_id=cfg.feature_id,
        choreography_ref=cfg.choreography_ref,
        actor_role=cfg.actor_role,
        default_rto_seconds=cfg.default_rto_seconds,
    )

    export_digest: str | None = None
    if summary.complete and cfg.audit_export_path is not None:
        export = service.export_audit_trail(
            card_id=cfg.card_id, choreography_ref=cfg.choreography_ref
        )
        JsonAuditTrailExporter().write_export(cfg.audit_export_path, export)
        export_digest = export.export_digest

    if args.json_log:
        details = {
            "recorded_count": summary.recorded_count,
            "replayed_count": summary.replayed_count,
            "gap_count": len(summary.gap_reports),
            "chain_valid": summary.chain_verification.valid,
        }
        if export_digest is not None:
            details["export_digest"] = export_digest
        emit_continuity_log(
            event="continuity.repository_audit",
            card_id=cfg.card_id,
            failure_mode_id="REPOSITORY",
            outcome="OK" if summary.complete else "FAIL",
            entry_hash=summary.chain_verification.head_hash,
            details=details,
        )

    if not summary.complete:
        for gap in summary.gap_reports:
            codes = ", ".join(issue.code for issue in gap.issues)
            print(
                f"continuity-audit: FAIL {gap.failure_mode_id} ({gap.detection_ref}): {codes}",
                file=sys.stderr,
            )
        if summary.recorded_count == 0 and summary.replayed_count == 0 and not summary.gap_reports:
            print("continuity-audit: FAIL no failure modes discovered", file=sys.stderr)
        return 1

    print(
        f"continuity-audit: OK {summary.recorded_count + summary.replayed_count} failure modes verified "
        f"(recorded={summary.recorded_count}, replayed={summary.replayed_count}, "
        f"chain_head={summary.chain_verification.head_hash[:12]})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
