#!/usr/bin/env python3
"""Validate service SLO ownership and recovery documentation inputs (PLT-793).

Reads configuration from environment variables (Twelve-Factor III):
  FBX_REPO_ROOT         Repository root directory (default: .)
  FBX_CHOREOGRAPHY_REF  Choreography reference path (default: docs/README.md)
  FBX_AUDIT_STORE_PATH  Optional JSONL audit store path (in-memory if unset)
  FBX_CARD_ID           Card identifier (default: PLT-793)
  FBX_ACTOR_ROLE        Canonical role identifier (default: owner)
  FBX_SLO_WINDOW_DAYS   Rolling SLO window in days (default: 30)
  FBX_STRICT_ANONYMITY  Enforce role-only anonymity (default: true)
"""
from __future__ import annotations

import argparse
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from service_slo_ownership.adapters import (
    InMemoryOwnershipAuditStore,
    JsonlOwnershipAuditStore,
    RepoSloEvidenceAdapter,
    SystemClock,
)
from service_slo_ownership.config import SloOwnershipConfig, emit_ownership_log
from service_slo_ownership.service import ServiceSloOwnershipService


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json-log",
        action="store_true",
        help="Emit structured JSON summary to stdout",
    )
    args = parser.parse_args(argv)

    cfg = SloOwnershipConfig.from_env()
    store = (
        JsonlOwnershipAuditStore(cfg.audit_store_path)
        if cfg.audit_store_path is not None
        else InMemoryOwnershipAuditStore()
    )
    service = ServiceSloOwnershipService(
        evidence_repo=RepoSloEvidenceAdapter(cfg.repo_root),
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
        window_days=cfg.window_days,
    )

    if args.json_log:
        emit_ownership_log(
            event="slo_ownership.repository_audit",
            card_id=cfg.card_id,
            service_id="REPOSITORY",
            outcome="OK" if summary.complete else "FAIL",
            entry_hash=summary.chain_verification.head_hash,
            details={
                "validated_count": summary.validated_count,
                "failed_count": len(summary.failed_reports),
                "chain_valid": summary.chain_verification.valid,
            },
        )

    if not summary.complete:
        for report in summary.failed_reports:
            codes = ", ".join(issue.code for issue in report.issues)
            print(
                f"slo-ownership-audit: FAIL {report.service_id}/{report.slo_name} "
                f"({report.slo_spec_ref}): {codes}",
                file=sys.stderr,
            )
        if summary.validated_count == 0 and not summary.failed_reports:
            print("slo-ownership-audit: FAIL no service SLOs discovered", file=sys.stderr)
        return 1

    print(
        f"slo-ownership-audit: OK {summary.validated_count} service SLOs verified "
        f"(chain_head={summary.chain_verification.head_hash[:12]})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
