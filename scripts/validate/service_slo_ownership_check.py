#!/usr/bin/env python3
"""Validate platform service SLO ownership and recovery documentation audit trail (PLT-774).

Reads configuration from environment variables (Twelve-Factor III):
  FBX_REPO_ROOT             Repository root directory (default: .)
  FBX_CHOREOGRAPHY_REF      Choreography reference path (default: docs/README.md)
  FBX_SLO_AUDIT_STORE_PATH  Optional JSONL audit trail path (in-memory if unset)
  FBX_CARD_ID               Card identifier (default: PLT-774)
  FBX_ACTOR_ROLE            Canonical role identifier (default: owner)
  FBX_STRICT_ANONYMITY      Enforce role-only anonymity (default: true)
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
    InMemorySloOwnershipAuditStore,
    JsonlSloOwnershipAuditStore,
    RepoSloEvidenceAdapter,
    SystemClock,
)
from service_slo_ownership.config import SloOwnershipConfig, emit_slo_audit_log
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
        JsonlSloOwnershipAuditStore(cfg.audit_store_path)
        if cfg.audit_store_path is not None
        else InMemorySloOwnershipAuditStore()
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
    )

    if args.json_log:
        emit_slo_audit_log(
            event="slo_ownership.repository_audit",
            card_id=cfg.card_id,
            service_id="REPOSITORY",
            outcome="OK" if summary.complete else "FAIL",
            entry_hash=summary.trail_verification.head_hash,
            details={
                "recorded_count": summary.recorded_count,
                "gap_count": len(summary.validation_reports),
                "trail_valid": summary.trail_verification.valid,
            },
        )

    if not summary.complete:
        for report in summary.validation_reports:
            codes = ", ".join(issue.code for issue in report.issues)
            print(
                f"slo-ownership-audit: FAIL {report.service_id}/{report.objective_name} "
                f"({report.slo_spec_ref}): {codes}",
                file=sys.stderr,
            )
        if summary.recorded_count == 0 and not summary.validation_reports:
            print(
                "slo-ownership-audit: FAIL no service objectives discovered",
                file=sys.stderr,
            )
        return 1

    print(
        f"slo-ownership-audit: OK {summary.recorded_count} service objectives verified "
        f"(trail_entries={summary.trail_verification.entry_count}, "
        f"trail_head={summary.trail_verification.head_hash[:12]})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
