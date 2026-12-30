#!/usr/bin/env python3
"""Validate platform service objective ownership and recovery documentation (PLT-798).

Reads configuration from environment variables (Twelve-Factor III):
  FBX_REPO_ROOT                Repository root directory (default: .)
  FBX_CHOREOGRAPHY_REF         Choreography reference path (default: docs/README.md)
  FBX_AUDIT_STORE_PATH         Optional JSONL ownership store path (in-memory if unset)
  FBX_CARD_ID                  Card identifier (default: PLT-798)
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

from service_slo_ownership.adapters import (
    JsonlConcurrentOwnershipStore,
    RepoSloEvidenceAdapter,
    SystemClock,
    ThreadSafeInMemoryOwnershipStore,
)
from service_slo_ownership.config import SloOwnershipConfig, emit_slo_ownership_log
from service_slo_ownership.service import ServiceSloOwnershipService


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json-log",
        action="store_true",
        help="Emit structured JSON summary to stdout",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Override maximum concurrent audit worker threads",
    )
    args = parser.parse_args(argv)

    try:
        cfg = SloOwnershipConfig.from_env()
    except ValueError as exc:
        print(f"slo-ownership-config: FAIL {exc}", file=sys.stderr)
        return 1

    workers = args.workers if args.workers is not None else cfg.max_concurrency_workers
    store = (
        JsonlConcurrentOwnershipStore(cfg.audit_store_path)
        if cfg.audit_store_path is not None
        else ThreadSafeInMemoryOwnershipStore()
    )
    service = ServiceSloOwnershipService(
        evidence_repo=RepoSloEvidenceAdapter(cfg.repo_root),
        ownership_store=store,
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
        emit_slo_ownership_log(
            event="slo_ownership.repository_audit",
            card_id=cfg.card_id,
            objective_key="REPOSITORY",
            outcome="OK" if summary.complete else "FAIL",
            entry_hash=summary.chain_verification.head_hash,
            details={
                "recorded_count": summary.recorded_count,
                "replayed_count": summary.replayed_count,
                "gap_count": len(summary.gap_reports),
                "chain_valid": summary.chain_verification.valid,
                "workers": workers,
            },
        )

    if not summary.complete:
        for gap in summary.gap_reports:
            codes = ", ".join(issue.code for issue in gap.issues)
            print(
                f"slo-ownership-audit: FAIL {gap.service_id}:{gap.slo_name} "
                f"({gap.slo_spec_ref}): {codes}",
                file=sys.stderr,
            )
        if summary.recorded_count == 0 and summary.replayed_count == 0 and not summary.gap_reports:
            print("slo-ownership-audit: FAIL no service objectives discovered", file=sys.stderr)
        return 1

    print(
        f"slo-ownership-audit: OK {summary.recorded_count + summary.replayed_count} "
        f"service objectives verified (recorded={summary.recorded_count}, "
        f"replayed={summary.replayed_count}, chain_head={summary.chain_verification.head_hash[:12]})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
