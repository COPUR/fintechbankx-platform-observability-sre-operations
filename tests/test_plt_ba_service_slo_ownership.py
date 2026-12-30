"""Gherkin acceptance and unit tests for PLT-793 service SLO ownership input validation."""
from __future__ import annotations

import io
import json
import math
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

from tests.steps import plt_ba_service_slo_ownership_steps as gherkin_steps

FEATURE_FILE = (
    ROOT
    / "tests"
    / "features"
    / "plt-ba"
    / "plt_ba_service_slo_ownership_followup_7.feature"
)


class TestPlt793GherkinAcceptance(unittest.TestCase):
    """Execute PLT-793 Gherkin specification scenarios end-to-end."""

    def test_gherkin_feature_tags_and_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in (
            "@PLT-793",
            "@UC-BA-01",
            "@BA-FS-01",
            "@BA-F01",
            "@ba-mvp",
            "@p0",
            "@happy",
            "@negative",
        ):
            self.assertIn(tag, text)
        executed = gherkin_steps.run_feature_file(FEATURE_FILE)
        self.assertEqual(len(executed), 2)
        self.assertEqual(len(executed[0][1]), 3)
        self.assertEqual(len(executed[1][1]), 3)


class TestPlt793ServiceSloOwnershipValidation(unittest.TestCase):
    """Unit and integration tests for PLT-793 input validation, persistence, config, and CLI."""

    def _make_service(self, repo_root: pathlib.Path | None = None, store=None):
        from service_slo_ownership.adapters import (
            InMemoryOwnershipAuditStore,
            RepoSloEvidenceAdapter,
            SystemClock,
        )
        from service_slo_ownership.service import ServiceSloOwnershipService

        audit_store = store if store is not None else InMemoryOwnershipAuditStore()
        evidence = RepoSloEvidenceAdapter(repo_root or ROOT)
        return (
            ServiceSloOwnershipService(
                evidence_repo=evidence,
                audit_store=audit_store,
                clock=SystemClock(),
            ),
            audit_store,
        )

    def _valid_request(self, **overrides):
        from service_slo_ownership.domain import ServiceSloOwnershipRequest

        payload = {
            "card_id": "PLT-793",
            "use_case_id": "UC-BA-01",
            "feature_set_id": "BA-FS-01",
            "feature_id": "BA-F01",
            "service_id": "svc-acc-accounts-ledger",
            "namespace": "corebanking",
            "owner_role": "corebanking-squad",
            "slo_name": "requests-availability",
            "objective_pct": 99.9,
            "window_days": 30,
            "choreography_ref": "docs/README.md",
            "slo_spec_ref": "slo/svc-acc-accounts-ledger.yaml",
            "recovery_runbook_ref": "docs/runbooks/SLOAvailabilityBudgetBurn.md",
            "actor_role": "owner",
        }
        payload.update(overrides)
        return ServiceSloOwnershipRequest(**payload)

    def test_valid_registration_records_chained_audit_entries(self) -> None:
        service, store = self._make_service()

        out1 = service.register_slo_ownership(self._valid_request())
        out2 = service.register_slo_ownership(
            self._valid_request(
                slo_name="requests-latency",
                objective_pct=99.0,
                recovery_runbook_ref="docs/runbooks/SLOLatencyBudgetBurn.md",
            )
        )

        self.assertEqual(out1.audit_entry.sequence, 1)
        self.assertEqual(out2.audit_entry.sequence, 2)
        self.assertEqual(out2.audit_entry.previous_hash, out1.audit_entry.entry_hash)
        self.assertEqual(len(store.list_records()), 2)
        self.assertEqual(len(store.list_audit_entries()), 2)
        verification = service.verify_audit_chain()
        self.assertTrue(verification.valid)
        self.assertEqual(verification.entry_count, 2)

    def test_input_validation_fails_closed_for_all_invalid_fields(self) -> None:
        from service_slo_ownership.domain import InputValidationError

        service, store = self._make_service()
        service.register_slo_ownership(self._valid_request())

        bad_cases = [
            (self._valid_request(card_id=" "), "MISSING_CARD_ID"),
            (self._valid_request(use_case_id=""), "MISSING_USE_CASE_ID"),
            (self._valid_request(feature_set_id=""), "MISSING_FEATURE_SET_ID"),
            (self._valid_request(feature_id=""), "MISSING_FEATURE_ID"),
            (self._valid_request(service_id="accounts"), "INVALID_SERVICE_ID"),
            (self._valid_request(namespace="Core_Banking"), "INVALID_NAMESPACE"),
            (self._valid_request(owner_role="alice@example.invalid"), "ANONYMITY_VIOLATION"),
            (self._valid_request(actor_role="bob@example.invalid"), "ANONYMITY_VIOLATION"),
            (self._valid_request(slo_name="Requests Availability"), "INVALID_SLO_NAME"),
            (self._valid_request(objective_pct=0.0), "INVALID_OBJECTIVE_TARGET"),
            (self._valid_request(objective_pct=100.1), "INVALID_OBJECTIVE_TARGET"),
            (self._valid_request(objective_pct=math.nan), "INVALID_OBJECTIVE_TARGET"),
            (self._valid_request(objective_pct=True), "INVALID_OBJECTIVE_TARGET"),
            (self._valid_request(window_days=0), "INVALID_WINDOW_DAYS"),
            (self._valid_request(window_days=400), "INVALID_WINDOW_DAYS"),
            (self._valid_request(window_days=True), "INVALID_WINDOW_DAYS"),
            (self._valid_request(choreography_ref=""), "MISSING_CHOREOGRAPHY_REF"),
            (self._valid_request(choreography_ref="../escape.md"), "INVALID_PATH"),
            (self._valid_request(choreography_ref="docs/NO_SUCH.md"), "CHOREOGRAPHY_REF_NOT_FOUND"),
            (self._valid_request(slo_spec_ref=""), "MISSING_SLO_SPEC"),
            (self._valid_request(slo_spec_ref="/etc/passwd"), "INVALID_PATH"),
            (self._valid_request(slo_spec_ref="slo/missing.yaml"), "SLO_SPEC_NOT_FOUND"),
            (
                self._valid_request(owner_role="payments-squad"),
                "SLO_SPEC_MISMATCH",
            ),
            (
                self._valid_request(slo_name="unknown-slo"),
                "SLO_SPEC_MISMATCH",
            ),
            (self._valid_request(recovery_runbook_ref=""), "MISSING_RECOVERY_RUNBOOK"),
            (self._valid_request(recovery_runbook_ref="../runbook.md"), "INVALID_PATH"),
            (
                self._valid_request(recovery_runbook_ref="docs/runbooks/Missing.md"),
                "RECOVERY_RUNBOOK_NOT_FOUND",
            ),
            (
                self._valid_request(recovery_runbook_ref="docs/README.md"),
                "INCOMPLETE_RECOVERY_RUNBOOK",
            ),
        ]

        for bad_req, expected_code in bad_cases:
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(InputValidationError) as ctx:
                    service.register_slo_ownership(bad_req)
                codes = {issue.code for issue in ctx.exception.report.issues}
                self.assertIn(expected_code, codes)
                self.assertFalse(ctx.exception.report.valid)
                self.assertFalse(ctx.exception.report.to_dict()["valid"])
                self.assertEqual(len(store.list_records()), 1)
                self.assertEqual(len(store.list_audit_entries()), 1)

    def test_state_transitions_and_path_guards(self) -> None:
        from service_slo_ownership.domain import (
            InvalidOwnershipTransitionError,
            OwnershipReviewState,
            assert_valid_transition,
            is_safe_repo_relative_path,
        )

        assert_valid_transition(OwnershipReviewState.DRAFT, OwnershipReviewState.VALIDATED)
        assert_valid_transition(OwnershipReviewState.VALIDATED, OwnershipReviewState.RECORDED)
        assert_valid_transition(OwnershipReviewState.DRAFT, OwnershipReviewState.REJECTED)
        with self.assertRaises(InvalidOwnershipTransitionError):
            assert_valid_transition(OwnershipReviewState.DRAFT, OwnershipReviewState.RECORDED)
        with self.assertRaises(InvalidOwnershipTransitionError):
            assert_valid_transition(OwnershipReviewState.RECORDED, OwnershipReviewState.DRAFT)

        for bad_path in ("", " slo/a.yaml", "slo\\a.yaml", "/abs/a.yaml", "~/a", "C:a", "a/../b"):
            self.assertFalse(is_safe_repo_relative_path(bad_path))
        self.assertTrue(is_safe_repo_relative_path("slo/svc-acc-accounts-ledger.yaml"))

    def test_jsonl_store_persistence_reload_and_tamper_detection(self) -> None:
        from service_slo_ownership.adapters import JsonlOwnershipAuditStore
        from service_slo_ownership.domain import (
            GENESIS_HASH,
            OwnershipAuditEntry,
            OwnershipReviewState,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "slo-ownership" / "audit.jsonl"
            store = JsonlOwnershipAuditStore(store_path)
            service, _ = self._make_service(store=store)

            out1 = service.register_slo_ownership(self._valid_request())
            self.assertTrue(store_path.is_file())

            reloaded_store = JsonlOwnershipAuditStore(store_path)
            reloaded_service, _ = self._make_service(store=reloaded_store)
            self.assertEqual(len(reloaded_store.list_records()), 1)
            self.assertEqual(len(reloaded_store.list_audit_entries()), 1)
            self.assertTrue(reloaded_service.verify_audit_chain().valid)

            bad_entry = OwnershipAuditEntry(
                sequence=99,
                previous_hash="f" * 64,
                timestamp_utc="2026-12-30T00:00:00Z",
                card_id="PLT-793",
                service_id="svc-acc-accounts-ledger",
                owner_role="corebanking-squad",
                slo_name="requests-availability",
                from_state=OwnershipReviewState.VALIDATED,
                to_state=OwnershipReviewState.RECORDED,
                slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
                recovery_runbook_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
                actor_role="owner",
                entry_hash=GENESIS_HASH,
            )
            with self.assertRaises(RuntimeError):
                reloaded_store.commit_atomic(out1.record, bad_entry)

            jstore2 = JsonlOwnershipAuditStore(pathlib.Path(tmpdir) / "rollback.jsonl")
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    jstore2.commit_atomic(out1.record, out1.audit_entry)
            self.assertEqual(len(jstore2.list_audit_entries()), 0)

            lines = store_path.read_text(encoding="utf-8").splitlines()
            rec = json.loads(lines[0])
            rec["entry"]["owner_role"] = "tampered-squad"
            lines[0] = json.dumps(rec, sort_keys=True)
            store_path.write_text("\n".join(lines) + "\n\n", encoding="utf-8")

            tampered_store = JsonlOwnershipAuditStore(store_path)
            tampered_store._entries.append(bad_entry)
            tampered_service, _ = self._make_service(store=tampered_store)
            verification = tampered_service.verify_audit_chain()
            self.assertFalse(verification.valid)
            self.assertTrue(any("tampered entry_hash" in e for e in verification.errors))
            self.assertTrue(any("sequence gap" in e for e in verification.errors))
            self.assertTrue(any("broken previous_hash" in e for e in verification.errors))

    def test_audit_repository_on_real_and_synthetic_repos(self) -> None:
        service, _ = self._make_service()
        summary = service.audit_repository(
            card_id="PLT-793",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            choreography_ref="docs/README.md",
            actor_role="owner",
            window_days=30,
        )
        self.assertTrue(summary.complete, f"Unexpected reports: {summary.failed_reports}")
        self.assertGreaterEqual(summary.validated_count, 12)
        self.assertTrue(summary.chain_verification.valid)

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            (repo / "docs" / "runbooks").mkdir(parents=True)
            (repo / "slo").mkdir(parents=True)
            (repo / "docs" / "README.md").write_text("# Docs\n", encoding="utf-8")
            (repo / "docs" / "runbooks" / "BrokenRunbook.md").write_text(
                "# BrokenRunbook\n\n## Meaning\nNo recovery sections.\n",
                encoding="utf-8",
            )
            (repo / "slo" / "svc-demo-payments.yaml").write_text(
                'version: "prometheus/v1"\n'
                'service: "svc-demo-payments"\n'
                "labels:\n"
                "  service_id: svc-demo-payments\n"
                "  namespace: payments\n"
                "  owner: bad@example.invalid\n"
                "slos:\n"
                '  - name: "requests-availability"\n'
                "    objective: 105\n"
                "    alerting:\n"
                "      annotations:\n"
                '        runbook_url: "https://example.invalid/docs/runbooks/BrokenRunbook.md"\n',
                encoding="utf-8",
            )
            synth_service, _ = self._make_service(repo_root=repo)
            synth_summary = synth_service.audit_repository(
                card_id="PLT-793",
                use_case_id="UC-BA-01",
                feature_set_id="BA-FS-01",
                feature_id="BA-F01",
                choreography_ref="docs/README.md",
                actor_role="owner",
                window_days=30,
            )
            self.assertFalse(synth_summary.complete)
            self.assertEqual(len(synth_summary.failed_reports), 1)
            codes = {i.code for i in synth_summary.failed_reports[0].issues}
            self.assertIn("ANONYMITY_VIOLATION", codes)
            self.assertIn("INVALID_OBJECTIVE_TARGET", codes)
            self.assertIn("INCOMPLETE_RECOVERY_RUNBOOK", codes)
            self.assertIsNone(synth_service.evidence_repo._resolve_confined("../outside"))

    def test_twelve_factor_config_logging_and_cli_branches(self) -> None:
        from scripts.validate import service_slo_ownership_check as cli
        from service_slo_ownership.config import SloOwnershipConfig, emit_ownership_log

        cfg = SloOwnershipConfig.from_env(
            {"FBX_REPO_ROOT": str(ROOT), "FBX_SLO_WINDOW_DAYS": "28"}
        )
        self.assertEqual(cfg.window_days, 28)
        self.assertTrue(cfg.strict_anonymity)
        cfg_bool = SloOwnershipConfig.from_env({"FBX_STRICT_ANONYMITY": "false"})
        self.assertFalse(cfg_bool.strict_anonymity)

        log_buf = io.StringIO()
        with redirect_stdout(log_buf):
            emit_ownership_log(
                event="slo_ownership.validated",
                card_id="PLT-793",
                service_id="svc-acc-accounts-ledger",
                outcome="RECORDED",
                entry_hash="abc",
                details={"objective_pct": 99.9},
            )
        parsed = json.loads(log_buf.getvalue().strip())
        self.assertEqual(parsed["event"], "slo_ownership.validated")

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "cli.jsonl"
            out_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(ROOT),
                    "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                    "FBX_AUDIT_STORE_PATH": str(store_path),
                },
                clear=False,
            ), redirect_stdout(out_buf):
                rc = cli.main(["--json-log"])
            self.assertEqual(rc, 0)
            self.assertTrue(store_path.is_file())
            self.assertIn("slo-ownership-audit: OK", out_buf.getvalue())

            empty_dir = pathlib.Path(tmpdir) / "empty"
            empty_dir.mkdir()
            err_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {"FBX_REPO_ROOT": str(empty_dir), "FBX_AUDIT_STORE_PATH": ""},
                clear=False,
            ), mock.patch("sys.stderr", err_buf):
                rc_empty = cli.main([])
            self.assertEqual(rc_empty, 1)
            self.assertIn("no service SLOs discovered", err_buf.getvalue())

            err_buf2 = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(ROOT),
                    "FBX_CHOREOGRAPHY_REF": "docs/MISSING.md",
                    "FBX_AUDIT_STORE_PATH": "",
                },
                clear=False,
            ), mock.patch("sys.stderr", err_buf2):
                rc_bad = cli.main([])
            self.assertEqual(rc_bad, 1)
            self.assertIn("slo-ownership-audit: FAIL", err_buf2.getvalue())

        cli_path = ROOT / "scripts" / "validate" / "service_slo_ownership_check.py"
        proc = subprocess.run(
            [sys.executable, str(cli_path)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("slo-ownership-audit: OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
