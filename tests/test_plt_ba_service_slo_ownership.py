"""Gherkin acceptance and unit tests for PLT-774 SLO ownership & recovery audit trail."""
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

from tests.steps import plt_ba_service_slo_ownership_steps as gherkin_steps

FEATURE_FILE = (
    ROOT
    / "tests"
    / "features"
    / "plt-ba"
    / "plt_ba_service_slo_ownership_followup_4.feature"
)


class TestPlt774GherkinAcceptance(unittest.TestCase):
    """Execute PLT-774 Gherkin specification scenarios end-to-end."""

    def test_gherkin_feature_tags_and_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in (
            "@PLT-774",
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


class TestPlt774ServiceSloOwnershipAuditTrail(unittest.TestCase):
    """Unit and integration tests for SLO ownership, recovery docs, audit trail, config, and CLI."""

    def _make_service(self, repo_root: pathlib.Path | None = None, store=None):
        from service_slo_ownership.adapters import (
            InMemorySloOwnershipAuditStore,
            RepoSloEvidenceAdapter,
            SystemClock,
        )
        from service_slo_ownership.service import ServiceSloOwnershipService

        audit_store = store if store is not None else InMemorySloOwnershipAuditStore()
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
        from service_slo_ownership.domain import SloOwnershipRequest

        payload = {
            "card_id": "PLT-774",
            "use_case_id": "UC-BA-01",
            "feature_set_id": "BA-FS-01",
            "feature_id": "BA-F01",
            "service_id": "svc-acc-accounts-ledger",
            "objective_name": "requests-availability",
            "objective_target": 99.9,
            "owner_role": "corebanking-squad",
            "choreography_ref": "docs/README.md",
            "slo_spec_ref": "slo/svc-acc-accounts-ledger.yaml",
            "generated_rule_ref": "prometheus/rules/generated/slo-svc-acc-accounts-ledger.rules.yml",
            "alert_name": "SLOAvailabilityBudgetBurn",
            "recovery_doc_ref": "docs/runbooks/SLOAvailabilityBudgetBurn.md",
            "actor_role": "owner",
            "change_reason": "slo-ownership-verification",
        }
        payload.update(overrides)
        return SloOwnershipRequest(**payload)

    def test_audit_trail_chaining_and_querying(self) -> None:
        service, store = self._make_service()

        out1 = service.record_ownership(self._valid_request())
        out2 = service.record_ownership(
            self._valid_request(
                objective_name="requests-latency",
                objective_target=99.0,
                alert_name="SLOLatencyBudgetBurn",
                recovery_doc_ref="docs/runbooks/SLOLatencyBudgetBurn.md",
                change_reason="latency-slo-audit",
            )
        )
        out3 = service.record_ownership(
            self._valid_request(
                service_id="svc-ln-loan-lifecycle",
                owner_role="lending-squad",
                slo_spec_ref="slo/svc-ln-loan-lifecycle.yaml",
                generated_rule_ref="prometheus/rules/generated/slo-svc-ln-loan-lifecycle.rules.yml",
            )
        )

        self.assertEqual(out1.audit_entry.sequence, 1)
        self.assertEqual(out2.audit_entry.sequence, 2)
        self.assertEqual(out2.audit_entry.previous_hash, out1.audit_entry.entry_hash)
        self.assertEqual(out3.audit_entry.sequence, 3)
        self.assertEqual(out3.audit_entry.previous_hash, out2.audit_entry.entry_hash)

        verification = service.verify_audit_trail()
        self.assertTrue(verification.valid)
        self.assertEqual(verification.entry_count, 3)
        self.assertEqual(verification.head_hash, out3.audit_entry.entry_hash)

        self.assertEqual(len(service.query_audit_trail()), 3)
        self.assertEqual(len(service.query_audit_trail(service_id="svc-acc-accounts-ledger")), 2)
        self.assertEqual(len(service.query_audit_trail(owner_role="lending-squad")), 1)
        self.assertEqual(len(service.query_audit_trail(service_id="svc-unknown")), 0)
        self.assertEqual(len(store.list_records()), 3)

    def test_validation_fails_closed_with_zero_state_corruption(self) -> None:
        from service_slo_ownership.domain import SloOwnershipValidationError

        service, store = self._make_service()
        service.record_ownership(self._valid_request())

        bad_cases = [
            (self._valid_request(service_id=""), "MISSING_SERVICE_ID"),
            (self._valid_request(objective_name=" "), "MISSING_OBJECTIVE_NAME"),
            (self._valid_request(objective_target=0.0), "INVALID_OBJECTIVE_TARGET"),
            (self._valid_request(objective_target=100.0), "INVALID_OBJECTIVE_TARGET"),
            (self._valid_request(owner_role="user@example.invalid"), "ANONYMITY_VIOLATION"),
            (self._valid_request(actor_role="Person Name"), "ANONYMITY_VIOLATION"),
            (self._valid_request(choreography_ref=""), "MISSING_CHOREOGRAPHY_REF"),
            (self._valid_request(choreography_ref="../escape.md"), "INVALID_PATH"),
            (self._valid_request(choreography_ref="docs/NO_SUCH_DOC.md"), "CHOREOGRAPHY_REF_NOT_FOUND"),
            (self._valid_request(slo_spec_ref=""), "MISSING_SLO_SPEC"),
            (self._valid_request(slo_spec_ref="slo/missing.yaml"), "SLO_SPEC_NOT_FOUND"),
            (self._valid_request(generated_rule_ref=""), "MISSING_GENERATED_RULE"),
            (self._valid_request(generated_rule_ref="prometheus/rules/generated/missing.yml"), "GENERATED_RULE_NOT_FOUND"),
            (self._valid_request(alert_name=""), "MISSING_ALERT_NAME"),
            (self._valid_request(alert_name="NonExistentAlert"), "ALERT_NOT_FOUND_IN_RULE"),
            (self._valid_request(recovery_doc_ref=""), "MISSING_RECOVERY_DOC"),
            (self._valid_request(recovery_doc_ref="docs/runbooks/Missing.md"), "RECOVERY_DOC_NOT_FOUND"),
            (self._valid_request(recovery_doc_ref="docs/README.md"), "INCOMPLETE_RECOVERY_DOC"),
            (self._valid_request(slo_spec_ref="../escape.yaml", recovery_doc_ref="../escape.md"), "INVALID_PATH"),
            (self._valid_request(card_id="", use_case_id="", feature_set_id="", feature_id="", change_reason=""), "MISSING_CARD_ID"),
        ]

        for bad_req, expected_code in bad_cases:
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(SloOwnershipValidationError) as ctx:
                    service.record_ownership(bad_req)
                codes = {issue.code for issue in ctx.exception.report.issues}
                self.assertIn(expected_code, codes)
                self.assertFalse(ctx.exception.report.complete)
                self.assertFalse(ctx.exception.report.to_dict()["complete"])
                self.assertEqual(len(store.list_records()), 1)
                self.assertEqual(len(store.list_audit_entries()), 1)

    def test_state_transitions_and_path_safety_guards(self) -> None:
        from service_slo_ownership.domain import (
            InvalidAuditTransitionError,
            OwnershipAuditState,
            assert_valid_transition,
            is_safe_repo_relative_path,
        )

        assert_valid_transition(OwnershipAuditState.DRAFT, OwnershipAuditState.VALIDATED)
        assert_valid_transition(OwnershipAuditState.VALIDATED, OwnershipAuditState.RECORDED)
        assert_valid_transition(OwnershipAuditState.DRAFT, OwnershipAuditState.REJECTED)
        with self.assertRaises(InvalidAuditTransitionError):
            assert_valid_transition(OwnershipAuditState.DRAFT, OwnershipAuditState.RECORDED)
        with self.assertRaises(InvalidAuditTransitionError):
            assert_valid_transition(OwnershipAuditState.RECORDED, OwnershipAuditState.DRAFT)

        for bad_path in ("", " docs/README.md", "docs\\a.md", "/etc/hosts", "~/a", "C:a", "a/../b"):
            self.assertFalse(is_safe_repo_relative_path(bad_path))
        self.assertTrue(is_safe_repo_relative_path("docs/README.md"))

    def test_jsonl_store_persistence_reload_and_tamper_detection(self) -> None:
        from service_slo_ownership.adapters import JsonlSloOwnershipAuditStore
        from service_slo_ownership.domain import (
            GENESIS_HASH,
            OwnershipAuditState,
            SloOwnershipAuditEntry,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "slo-audit" / "audit-trail.jsonl"
            store = JsonlSloOwnershipAuditStore(store_path)
            service, _ = self._make_service(store=store)

            out1 = service.record_ownership(self._valid_request())
            self.assertTrue(store_path.is_file())

            # Reload from disk and append a second entry chained to the persisted head
            reloaded_store = JsonlSloOwnershipAuditStore(store_path)
            reloaded_service, _ = self._make_service(store=reloaded_store)
            out2 = reloaded_service.record_ownership(
                self._valid_request(
                    objective_name="requests-latency",
                    objective_target=99.0,
                    alert_name="SLOLatencyBudgetBurn",
                    recovery_doc_ref="docs/runbooks/SLOLatencyBudgetBurn.md",
                )
            )
            self.assertEqual(out2.audit_entry.sequence, 2)
            self.assertEqual(out2.audit_entry.previous_hash, out1.audit_entry.entry_hash)
            self.assertTrue(reloaded_service.verify_audit_trail().valid)

            # Sequence guard and atomic write failure cleanup
            bad_entry = SloOwnershipAuditEntry(
                sequence=99,
                previous_hash="f" * 64,
                timestamp_utc="2026-12-30T00:00:00Z",
                card_id="PLT-774",
                service_id="svc-bad",
                objective_name="requests-availability",
                objective_target=99.9,
                owner_role="owner",
                from_state=OwnershipAuditState.VALIDATED,
                to_state=OwnershipAuditState.RECORDED,
                choreography_ref="docs/README.md",
                slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
                generated_rule_ref="prometheus/rules/generated/slo-svc-acc-accounts-ledger.rules.yml",
                alert_name="SLOAvailabilityBudgetBurn",
                recovery_doc_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
                actor_role="owner",
                change_reason="bad-seq",
                entry_hash=GENESIS_HASH,
            )
            with self.assertRaises(RuntimeError):
                reloaded_store.append_atomic(out1.record, bad_entry)

            jstore2 = JsonlSloOwnershipAuditStore(pathlib.Path(tmpdir) / "rollback.jsonl")
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    jstore2.append_atomic(out1.record, out1.audit_entry)
            self.assertEqual(len(jstore2.list_audit_entries()), 0)

            # Tamper detection on persisted file
            lines = store_path.read_text(encoding="utf-8").splitlines()
            rec = json.loads(lines[0])
            rec["entry"]["owner_role"] = "tampered-squad"
            lines[0] = json.dumps(rec, sort_keys=True)
            store_path.write_text("\n".join(lines) + "\n\n", encoding="utf-8")

            tampered_store = JsonlSloOwnershipAuditStore(store_path)
            tampered_store._entries.append(bad_entry)
            tampered_service, _ = self._make_service(store=tampered_store)
            verification = tampered_service.verify_audit_trail()
            self.assertFalse(verification.valid)
            self.assertTrue(any("tampered entry_hash" in e for e in verification.errors))
            self.assertTrue(any("sequence gap" in e for e in verification.errors))
            self.assertTrue(any("broken previous_hash" in e for e in verification.errors))

    def test_repository_audit_on_real_and_synthetic_repos(self) -> None:
        service, store = self._make_service()
        summary = service.audit_repository(
            card_id="PLT-774",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            choreography_ref="docs/README.md",
            actor_role="owner",
        )
        self.assertTrue(summary.complete, f"Unexpected gaps: {summary.validation_reports}")
        self.assertGreaterEqual(summary.recorded_count, 12)
        self.assertEqual(len(store.list_audit_entries()), summary.recorded_count)
        self.assertTrue(summary.trail_verification.valid)

        # Synthetic repo with an SLO missing recovery doc -> reported as validation gap
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            (repo / "slo").mkdir(parents=True)
            (repo / "docs" / "runbooks").mkdir(parents=True)
            (repo / "prometheus" / "rules" / "generated").mkdir(parents=True)
            (repo / "docs" / "README.md").write_text("# Docs\n", encoding="utf-8")
            (repo / "prometheus" / "rules" / "generated" / "slo-svc-demo.rules.yml").write_text(
                "groups:\n  - name: g\n    rules:\n      - alert: DemoBurn\n",
                encoding="utf-8",
            )
            (repo / "slo" / "svc-demo.yaml").write_text(
                'version: "prometheus/v1"\n'
                'service: "svc-demo"\n'
                "labels:\n"
                "  owner: demo-squad\n"
                "slos:\n"
                '  - name: "requests-availability"\n'
                "    objective: 99.9\n"
                "    alerting:\n"
                "      name: DemoBurn\n"
                "      annotations:\n"
                '        runbook_url: "https://example.invalid/blob/main/docs/runbooks/Missing.md"\n',
                encoding="utf-8",
            )
            synth_service, _ = self._make_service(repo_root=repo)
            synth_summary = synth_service.audit_repository(
                card_id="PLT-774",
                use_case_id="UC-BA-01",
                feature_set_id="BA-FS-01",
                feature_id="BA-F01",
                choreography_ref="docs/README.md",
                actor_role="owner",
            )
            self.assertFalse(synth_summary.complete)
            self.assertEqual(len(synth_summary.validation_reports), 1)
            self.assertFalse(synth_service.evidence_repo.alert_exists("docs/README.md", ""))
            self.assertFalse(synth_service.evidence_repo.alert_exists("docs/missing.md", "x"))
            self.assertFalse(synth_service.evidence_repo.recovery_doc_complete("docs/missing.md"))
            self.assertIsNone(synth_service.evidence_repo._resolve_confined("../outside"))

    def test_twelve_factor_config_logging_and_cli_branches(self) -> None:
        from service_slo_ownership.config import SloOwnershipConfig, emit_slo_audit_log
        from scripts.validate import service_slo_ownership_check as cli

        cfg = SloOwnershipConfig.from_env({"FBX_REPO_ROOT": str(ROOT), "FBX_ACTOR_ROLE": "sre-oncall"})
        self.assertEqual(cfg.actor_role, "sre-oncall")
        self.assertTrue(cfg.strict_anonymity)
        cfg_bool = SloOwnershipConfig.from_env({"FBX_STRICT_ANONYMITY": "false"})
        self.assertFalse(cfg_bool.strict_anonymity)

        log_buf = io.StringIO()
        with redirect_stdout(log_buf):
            emit_slo_audit_log(
                event="slo_ownership.recorded",
                card_id="PLT-774",
                service_id="svc-acc-accounts-ledger",
                outcome="RECORDED",
                entry_hash="abc",
                details={"objective_name": "requests-availability"},
            )
        parsed = json.loads(log_buf.getvalue().strip())
        self.assertEqual(parsed["event"], "slo_ownership.recorded")

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "cli-audit.jsonl"
            out_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(ROOT),
                    "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                    "FBX_SLO_AUDIT_STORE_PATH": str(store_path),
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
                {"FBX_REPO_ROOT": str(empty_dir), "FBX_SLO_AUDIT_STORE_PATH": ""},
                clear=False,
            ), mock.patch("sys.stderr", err_buf):
                rc_empty = cli.main([])
            self.assertEqual(rc_empty, 1)
            self.assertIn("no service objectives discovered", err_buf.getvalue())

            err_buf2 = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(ROOT),
                    "FBX_CHOREOGRAPHY_REF": "docs/MISSING.md",
                    "FBX_SLO_AUDIT_STORE_PATH": "",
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
