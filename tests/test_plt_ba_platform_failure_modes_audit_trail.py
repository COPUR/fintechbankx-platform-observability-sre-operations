"""Gherkin acceptance and unit tests for PLT-776 failure mode & continuity audit trail."""
from __future__ import annotations

import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
for candidate in (ROOT, SRC):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from tests.steps import plt_ba_platform_failure_modes_steps as gherkin_steps

FEATURE_FILE = (
    ROOT
    / "tests"
    / "features"
    / "plt-ba"
    / "plt_ba_platform_failure_modes_followup_5.feature"
)


class TestPlt776GherkinAcceptance(unittest.TestCase):
    """Execute PLT-776 Gherkin specification scenarios end-to-end."""

    def test_gherkin_feature_tags_and_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in ("@PLT-776", "@UC-BA-01", "@BA-FS-01", "@BA-F01", "@ba-mvp", "@p0", "@happy", "@negative"):
            self.assertIn(tag, text)
        executed = gherkin_steps.run_feature_file(FEATURE_FILE)
        self.assertEqual(len(executed), 2)
        self.assertEqual(len(executed[0][1]), 4)
        self.assertEqual(len(executed[1][1]), 4)


class TestPlt776AuditTrail(unittest.TestCase):
    """Unit and integration tests for audit trail query, integrity verification, export, and CLI."""

    def _make_service(self, repo_root: pathlib.Path | None = None, store=None, strict_anonymity: bool = True):
        from failure_mode_continuity.adapters import (
            InMemoryIdempotentAuditStore,
            RepoContinuityEvidenceAdapter,
            SystemClock,
        )
        from failure_mode_continuity.service import FailureModeContinuityService

        audit_store = store if store is not None else InMemoryIdempotentAuditStore()
        evidence = RepoContinuityEvidenceAdapter(repo_root or ROOT)
        return (
            FailureModeContinuityService(
                evidence_repo=evidence,
                audit_store=audit_store,
                clock=SystemClock(),
                strict_anonymity=strict_anonymity,
            ),
            audit_store,
        )

    def _valid_request(self, **overrides):
        from failure_mode_continuity.domain import FailureModeReviewRequest

        payload = {
            "card_id": "PLT-776",
            "use_case_id": "UC-BA-01",
            "feature_set_id": "BA-FS-01",
            "feature_id": "BA-F01",
            "failure_mode_id": "FM-OUTBOX-STALL-001",
            "choreography_ref": "docs/README.md",
            "detection_ref": "prometheus/rules/kafka-outbox.rules.yml",
            "detection_signal": "OutboxRelayStalled",
            "recovery_ref": "docs/runbooks/OutboxRelayStalled.md",
            "rto_seconds": 900,
            "actor_role": "owner",
            "idempotency_key": "fm-audit-001",
        }
        payload.update(overrides)
        return FailureModeReviewRequest(**payload)

    def test_audit_trail_query_filtering_bounds_and_snapshot_digest(self) -> None:
        from failure_mode_continuity.domain import AuditTrailError, AuditTrailQuery

        service, _ = self._make_service()
        service.process_review(self._valid_request(failure_mode_id="FM-1", idempotency_key="k-1"))
        service.process_review(
            self._valid_request(
                card_id="PLT-769",
                failure_mode_id="FM-2",
                actor_role="sre-lead",
                idempotency_key="k-2",
            )
        )
        service.process_review(self._valid_request(failure_mode_id="FM-3", idempotency_key="k-3"))

        all_snap = service.query_audit_trail(AuditTrailQuery())
        self.assertTrue(all_snap.chain_valid)
        self.assertEqual(all_snap.total_entries, 3)
        self.assertEqual(len(all_snap.entries), 3)
        self.assertEqual(len(all_snap.snapshot_digest), 64)
        self.assertEqual(all_snap.to_dict()["total_entries"], 3)

        by_card = service.query_audit_trail(AuditTrailQuery(card_id="PLT-776"))
        self.assertEqual([e.failure_mode_id for e in by_card.entries], ["FM-1", "FM-3"])

        by_role = service.query_audit_trail(AuditTrailQuery(actor_role="sre-lead"))
        self.assertEqual([e.failure_mode_id for e in by_role.entries], ["FM-2"])

        by_fm = service.query_audit_trail(AuditTrailQuery(failure_mode_id="FM-3"))
        self.assertEqual([e.sequence for e in by_fm.entries], [3])

        by_range = service.query_audit_trail(
            AuditTrailQuery(from_sequence=2, to_sequence=3, limit=1)
        )
        self.assertEqual([e.sequence for e in by_range.entries], [2])

        for bad_query in (
            AuditTrailQuery(from_sequence=0),
            AuditTrailQuery(from_sequence=3, to_sequence=2),
            AuditTrailQuery(limit=0),
            AuditTrailQuery(actor_role="bad@email.invalid"),
        ):
            with self.subTest(bad_query=bad_query):
                with self.assertRaises(AuditTrailError):
                    service.query_audit_trail(bad_query)

    def test_audit_trail_integrity_detects_record_mismatch_and_anonymity_violation(self) -> None:
        from failure_mode_continuity.domain import AuditTrailIntegrityError

        service, store = self._make_service()
        out = service.process_review(self._valid_request())

        valid_check = service.verify_audit_trail()
        self.assertTrue(valid_check.valid)
        self.assertEqual(valid_check.entry_count, 1)

        # Inject orphan record mismatch
        store._records.append(out.record)
        mismatch_check = service.verify_audit_trail()
        self.assertFalse(mismatch_check.valid)
        self.assertTrue(any("record count" in err for err in mismatch_check.errors))
        with self.assertRaises(AuditTrailIntegrityError):
            service.require_valid_audit_trail()

        # Fix count, tamper record field vs audit entry
        store._records.pop()
        bad_record = out.record.__class__(**{**out.record.to_dict(), "state": out.record.state, "recovery_ref": "docs/runbooks/Other.md"})
        store._records[0] = bad_record
        field_mismatch = service.verify_audit_trail()
        self.assertFalse(field_mismatch.valid)
        self.assertTrue(any("record mismatch" in err for err in field_mismatch.errors))

        # Test strict anonymity verification on non-canonical actor_role in audit trail
        permissive_service, permissive_store = self._make_service(strict_anonymity=False)
        permissive_service.process_review(
            self._valid_request(actor_role="person@example.invalid", idempotency_key="k-anon")
        )
        strict_service, _ = self._make_service(store=permissive_store, strict_anonymity=True)
        anon_check = strict_service.verify_audit_trail()
        self.assertFalse(anon_check.valid)
        self.assertTrue(any("anonymity" in err for err in anon_check.errors))

    def test_audit_trail_export_roundtrip_atomic_file_and_tamper_detection(self) -> None:
        from failure_mode_continuity.adapters import JsonAuditTrailExporter
        from failure_mode_continuity.domain import (
            AuditTrailExport,
            AuditTrailIntegrityError,
            verify_audit_trail_export,
        )

        service, _ = self._make_service()
        service.process_review(self._valid_request(failure_mode_id="FM-1", idempotency_key="e-1"))
        service.process_review(self._valid_request(failure_mode_id="FM-2", idempotency_key="e-2"))

        export = service.export_audit_trail(card_id="PLT-776", choreography_ref="docs/README.md")
        self.assertEqual(export.entry_count, 2)
        self.assertEqual(len(export.export_digest), 64)
        roundtrip = AuditTrailExport.from_dict(export.to_dict())
        self.assertEqual(roundtrip, export)

        verification = verify_audit_trail_export(export.to_dict(), strict_anonymity=True)
        self.assertTrue(verification.valid)
        self.assertEqual(verification.entry_count, 2)

        # Tamper digest
        bad_digest = export.to_dict()
        bad_digest["export_digest"] = "0" * 64
        res_digest = verify_audit_trail_export(bad_digest, strict_anonymity=True)
        self.assertFalse(res_digest.valid)
        self.assertTrue(any("export_digest" in err for err in res_digest.errors))

        # Tamper entry_count
        bad_count = export.to_dict()
        bad_count["entry_count"] = 99
        res_count = verify_audit_trail_export(bad_count, strict_anonymity=True)
        self.assertFalse(res_count.valid)

        # Tamper schema / malformed payload
        res_bad = verify_audit_trail_export({"entries": "not-a-list"}, strict_anonymity=True)
        self.assertFalse(res_bad.valid)
        with self.assertRaises(AuditTrailIntegrityError):
            service.require_valid_audit_trail_export(bad_digest)

        # Atomic JSON file export & load + failure cleanup
        with tempfile.TemporaryDirectory() as tmpdir:
            export_path = pathlib.Path(tmpdir) / "exports" / "audit-trail.json"
            exporter = JsonAuditTrailExporter()
            exporter.write_export(export_path, export)
            self.assertTrue(export_path.is_file())
            loaded = exporter.read_export(export_path)
            self.assertEqual(loaded, export)

            fail_path = pathlib.Path(tmpdir) / "exports" / "fail.json"
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    exporter.write_export(fail_path, export)
            self.assertFalse(fail_path.exists())

    def test_config_and_cli_audit_trail_export_and_verify(self) -> None:
        from failure_mode_continuity.config import ContinuityConfig
        from scripts.validate import failure_mode_continuity_check as cli

        with tempfile.TemporaryDirectory() as tmpdir:
            export_path = pathlib.Path(tmpdir) / "trail.json"
            cfg = ContinuityConfig.from_env(
                {
                    "FBX_REPO_ROOT": str(ROOT),
                    "FBX_CARD_ID": "PLT-776",
                    "FBX_AUDIT_EXPORT_PATH": str(export_path),
                }
            )
            self.assertEqual(cfg.audit_export_path, export_path.resolve())
            self.assertEqual(cfg.card_id, "PLT-776")

            out_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(ROOT),
                    "FBX_CARD_ID": "PLT-776",
                    "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                    "FBX_AUDIT_STORE_PATH": "",
                    "FBX_AUDIT_EXPORT_PATH": str(export_path),
                },
                clear=False,
            ), redirect_stdout(out_buf):
                rc = cli.main(["--json-log"])
            self.assertEqual(rc, 0)
            self.assertTrue(export_path.is_file())

            verify_buf = io.StringIO()
            with redirect_stdout(verify_buf):
                rc_verify = cli.main(["--verify-audit-trail", str(export_path)])
            self.assertEqual(rc_verify, 0)
            self.assertIn("audit-trail-verify: OK", verify_buf.getvalue())

            # Tamper the exported file and verify CLI fails closed with exit code 1
            data = json.loads(export_path.read_text(encoding="utf-8"))
            data["entries"][0]["actor_role"] = "tampered@example.invalid"
            export_path.write_text(json.dumps(data), encoding="utf-8")

            err_buf = io.StringIO()
            with mock.patch("sys.stderr", err_buf):
                rc_tampered = cli.main(["--verify-audit-trail", str(export_path)])
            self.assertEqual(rc_tampered, 1)
            self.assertIn("audit-trail-verify: FAIL", err_buf.getvalue())

            # Missing file fails closed
            err_missing = io.StringIO()
            with mock.patch("sys.stderr", err_missing):
                rc_missing = cli.main(["--verify-audit-trail", str(pathlib.Path(tmpdir) / "nope.json")])
            self.assertEqual(rc_missing, 1)

        cli_path = ROOT / "scripts" / "validate" / "failure_mode_continuity_check.py"
        proc = subprocess.run(
            [sys.executable, str(cli_path)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)


if __name__ == "__main__":
    unittest.main()
