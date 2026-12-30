#!/usr/bin/env python3
"""Validate platform failure mode and business continuity review idempotency (PLT-769).

Reads configuration from environment variables (Twelve-Factor III):
  FBX_REPO_ROOT           Repository root directory (default: .)
  FBX_CHOREOGRAPHY_REF    Choreography reference path (default: docs/README.md)
  FBX_AUDIT_STORE_PATH    Optional JSONL audit store path (in-memory if unset)
  FBX_CARD_ID             Card identifier (default: PLT-769)
  FBX_ACTOR_ROLE          Canonical role identifier (default: owner)
  FBX_DEFAULT_RTO_SECONDS Default RTO target in seconds (default: 900)
  FBX_STRICT_ANONYMITY    Enforce role-only anonymity (default: true)
"""
from __future__ import annotations

import argparse
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from failure_mode_continuity.adapters import (
    InMemoryIdempotentAuditStore,
    JsonlIdempotentAuditStore,
    RepoContinuityEvidenceAdapter,
    SystemClock,
)
from failure_mode_continuity.config import ContinuityConfig, emit_continuity_log
from failure_mode_continuity.service import FailureModeContinuityService


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json-log",
        action="store_true",
        help="Emit structured JSON summary to stdout",
    )
    args = parser.parse_args(argv)

    cfg = ContinuityConfig.from_env()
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
    )
    summary = service.audit_repository(
        card_id=cfg.card_id,
        use_case_id=cfg.use_case_id,
        feature_set_id=cfg.feature_set_id,
        feature_id=cfg.feature_id,
        choreography_ref=cfg.choreography_ref,
        actor_role=cfg.actor_role,
        default_rto_seconds=cfg.default_rto_seconds,
    )

    if args.json_log:
        emit_continuity_log(
            event="continuity.repository_audit",
            card_id=cfg.card_id,
            failure_mode_id="REPOSITORY",
            outcome="OK" if summary.complete else "FAIL",
            entry_hash=summary.chain_verification.head_hash,
            details={
                "recorded_count": summary.recorded_count,
                "replayed_count": summary.replayed_count,
                "gap_count": len(summary.gap_reports),
                "chain_valid": summary.chain_verification.valid,
            },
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
