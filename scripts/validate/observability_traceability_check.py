#!/usr/bin/env python3
"""Validate platform observability requirements traceability, audit trail, and input validation (PLT-780 / PLT-797).

Reads configuration from environment variables (Twelve-Factor III):
  FBX_REPO_ROOT         Repository root path (default: .)
  FBX_CHOREOGRAPHY_REF  Choreography document reference (default: docs/README.md)
  FBX_AUDIT_STORE_PATH  Optional JSONL audit trail output path (in-memory if unset)
  FBX_CARD_ID           Traceability card identifier (default: PLT-797)
  FBX_ACTOR_ROLE        Canonical actor role identifier (default: owner)
  FBX_STRICT_ANONYMITY  Enforce role-only anonymity (default: true)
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

from observability_traceability.adapters import (
    InMemoryAuditStore,
    JsonlAuditStore,
    RepoEvidenceAdapter,
    SystemClock,
)
from observability_traceability.config import TraceabilityConfig, emit_audit_log
from observability_traceability.domain import TraceabilityInputError
from observability_traceability.service import ObservabilityTraceabilityService


def _validate_request_file(
    request_file: pathlib.Path, *, service: ObservabilityTraceabilityService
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
        report = service.validate_raw_request_payload(payload)
    except TraceabilityInputError as exc:
        for issue in exc.report.issues:
            print(
                f"input-validation: FAIL {issue.field}: {issue.code} ({issue.message})",
                file=sys.stderr,
            )
        return 1

    if not report.complete:
        for issue in report.issues:
            print(
                f"input-validation: FAIL {issue.field}: {issue.code} ({issue.message})",
                file=sys.stderr,
            )
        return 1

    print(
        f"input-validation: OK {report.requirement_id} "
        f"(source={report.source}, indicator={report.indicator})"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json-log",
        action="store_true",
        help="Emit a structured JSON summary line to stdout",
    )
    parser.add_argument(
        "--validate-request",
        type=pathlib.Path,
        default=None,
        help="Validate a JSON observability traceability request fail-closed (0 writes)",
    )
    args = parser.parse_args(argv)

    try:
        cfg = TraceabilityConfig.from_env()
    except TraceabilityInputError as exc:
        for issue in exc.report.issues:
            print(
                f"traceability-config: FAIL {issue.field}: {issue.code} ({issue.message})",
                file=sys.stderr,
            )
        return 1

    store = (
        JsonlAuditStore(cfg.audit_store_path)
        if cfg.audit_store_path is not None
        else InMemoryAuditStore()
    )
    service = ObservabilityTraceabilityService(
        evidence_repo=RepoEvidenceAdapter(cfg.repo_root),
        audit_store=store,
        clock=SystemClock(),
        strict_anonymity=cfg.strict_anonymity,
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
    )

    if args.json_log:
        emit_audit_log(
            event="traceability.repository_audit",
            card_id=cfg.card_id,
            requirement_id="REPOSITORY",
            outcome="OK" if summary.complete else "FAIL",
            entry_hash=summary.chain_verification.head_hash,
            details={
                "recorded_count": summary.recorded_count,
                "incomplete_count": len(summary.incomplete_reports),
                "chain_valid": summary.chain_verification.valid,
            },
        )

    if not summary.complete:
        for report in summary.incomplete_reports:
            codes = ", ".join(issue.code for issue in report.issues)
            print(
                f"traceability-audit: FAIL {report.requirement_id} ({report.source}): {codes}",
                file=sys.stderr,
            )
        if not summary.chain_verification.valid:
            for err in summary.chain_verification.errors:
                print(f"traceability-audit: FAIL audit chain: {err}", file=sys.stderr)
        if summary.recorded_count == 0 and not summary.incomplete_reports:
            print("traceability-audit: FAIL no observability requirements discovered", file=sys.stderr)
        return 1

    print(
        f"traceability-audit: OK {summary.recorded_count} observability requirements traced "
        f"(choreography={summary.choreography_ref}, chain_head={summary.chain_verification.head_hash[:12]})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
