#!/usr/bin/env python3
"""Validate platform observability requirements traceability, audit trail & concurrency (PLT-780 / PLT-804).

Reads configuration from environment variables (Twelve-Factor III):
  FBX_REPO_ROOT                Repository root path (default: .)
  FBX_CHOREOGRAPHY_REF         Choreography document reference (default: docs/README.md)
  FBX_AUDIT_STORE_PATH         Optional JSONL audit trail output path (in-memory if unset)
  FBX_CARD_ID                  Traceability card identifier (default: PLT-804)
  FBX_ACTOR_ROLE               Canonical actor role identifier (default: owner)
  FBX_MAX_CONCURRENCY_WORKERS  Max concurrent audit workers (default: 4)
  FBX_STRICT_ANONYMITY         Enforce role-only anonymity (default: true)
"""
from __future__ import annotations

import argparse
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
from observability_traceability.service import ObservabilityTraceabilityService


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json-log",
        action="store_true",
        help="Emit a structured JSON summary line to stdout",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Override maximum concurrent audit worker threads",
    )
    args = parser.parse_args(argv)

    try:
        cfg = TraceabilityConfig.from_env()
    except ValueError as exc:
        print(f"traceability-config: FAIL {exc}", file=sys.stderr)
        return 1

    workers = args.workers if args.workers is not None else cfg.max_concurrency_workers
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
    summary = service.audit_repository(
        card_id=cfg.card_id,
        use_case_id=cfg.use_case_id,
        feature_set_id=cfg.feature_set_id,
        feature_id=cfg.feature_id,
        choreography_ref=cfg.choreography_ref,
        actor_role=cfg.actor_role,
        max_workers=workers,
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
