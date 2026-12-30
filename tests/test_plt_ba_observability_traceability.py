"""Gherkin acceptance and unit tests for PLT-771 observability requirements traceability."""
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

from tests.steps import plt_ba_observability_traceability_steps as gherkin_steps

FEATURE_FILE = (
    ROOT
    / "tests"
    / "features"
    / "plt-ba"
    / "plt_ba_observability_traceability_followup_3.feature"
)


class TestPlt771GherkinAcceptance(unittest.TestCase):
    """Execute PLT-771 Gherkin specification scenarios end-to-end."""

    def test_gherkin_feature_tags_and_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in (
            "@PLT-771",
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


class TestPlt771ObservabilityTraceabilityIdempotency(unittest.TestCase):
    """Unit and integration tests for FP1/FP2, idempotency, persistence, config, and CLI."""

    def _make_service(self, repo_root: pathlib.Path | None = None, store=None):
        from observability_traceability.adapters import (
            InMemoryIdempotentTraceabilityStore,
            RepoTraceabilityEvidenceAdapter,
            SystemClock,
        )
        from observability_traceability.service import ObservabilityTraceabilityService

        audit_store = store if store is not None else InMemoryIdempotentTraceabilityStore()
        evidence = RepoTraceabilityEvidenceAdapter(repo_root or ROOT)
        return (
            ObservabilityTraceabilityService(
                evidence_repo=evidence,
                audit_store=audit_store,
                clock=SystemClock(),
            ),
            audit_store,
        )

    def _valid_request(self, **overrides):
        from observability_traceability.domain import TraceabilityReviewRequest

        payload = {
            "card_id": "PLT-771",
            "use_case_id": "UC-BA-01",
            "feature_set_id": "BA-FS-01",
            "feature_id": "BA-F01",
            "requirement_id": "REQ-SLO-svc-ln-loan-lifecycle-requests-availability",
            "choreography_ref": "docs/README.md",
            "requirement_ref": "slo/svc-ln-loan-lifecycle.yaml",
            "telemetry_ref": "prometheus/rules/generated/slo-svc-ln-loan-lifecycle.rules.yml",
            "telemetry_signal": "SLOAvailabilityBudgetBurn",
            "verification_ref": "docs/runbooks/SLOAvailabilityBudgetBurn.md",
            "actor_role": "owner",
            "idempotency_key": "tr-001",
        }
        payload.update(overrides)
        return TraceabilityReviewRequest(**payload)

    def test_fp1_idempotent_replay_and_conflict_rejection(self) -> None:
        from observability_traceability.domain import IdempotencyConflictError

        service, store = self._make_service()
        req = self._valid_request()

        out1 = service.process_traceability(req)
        out2 = service.process_traceability(req)
        out3 = service.process_traceability(req)

        self.assertFalse(out1.replayed)
        self.assertTrue(out2.replayed)
        self.assertTrue(out3.replayed)
        self.assertEqual(out2.audit_entry.entry_hash, out1.audit_entry.entry_hash)
        self.assertEqual(len(store.list_records()), 1)
        self.assertEqual(len(store.list_audit_entries()), 1)

        # Conflicting payload with same idempotency key fails closed with zero state corruption
        conflict_req = self._valid_request(telemetry_signal="SLOLatencyBudgetBurn")
        with self.assertRaises(IdempotencyConflictError):
            service.process_traceability(conflict_req)
        self.assertEqual(len(store.list_records()), 1)
        self.assertEqual(len(store.list_audit_entries()), 1)

        # Second distinct requirement links cleanly to previous hash
        second_req = self._valid_request(
            requirement_id="REQ-PROM-kafka-outbox-OutboxRelayStalled",
            requirement_ref="docs/observability/PLATFORM_OBSERVABILITY.md",
            telemetry_ref="prometheus/rules/kafka-outbox.rules.yml",
            telemetry_signal="OutboxRelayStalled",
            verification_ref="docs/runbooks/OutboxRelayStalled.md",
            idempotency_key="tr-002",
        )
        out_second = service.process_traceability(second_req)
        self.assertFalse(out_second.replayed)
        self.assertEqual(out_second.audit_entry.sequence, 2)
        self.assertEqual(out_second.audit_entry.previous_hash, out1.audit_entry.entry_hash)

        verification = service.verify_audit_chain()
        self.assertTrue(verification.valid)
        self.assertEqual(verification.entry_count, 2)
        self.assertEqual(verification.head_hash, out_second.audit_entry.entry_hash)

    def test_fp2_traceability_gap_validation_fails_closed(self) -> None:
        from observability_traceability.domain import TraceabilityGapError

        service, store = self._make_service()

        # Blank fields + invalid anonymity
        bad_req = self._valid_request(
            card_id="",
            use_case_id="",
            feature_set_id="",
            feature_id="",
            requirement_id="",
            choreography_ref="",
            requirement_ref="",
            telemetry_ref="",
            telemetry_signal="",
            verification_ref="",
            actor_role="user@example.com",
            idempotency_key="",
        )
        report = service.validate_traceability(bad_req)
        self.assertFalse(report.complete)
        codes = {issue.code for issue in report.issues}
        for expected in (
            "MISSING_CARD_ID",
            "MISSING_USE_CASE_ID",
            "MISSING_FEATURE_SET_ID",
            "MISSING_FEATURE_ID",
            "MISSING_REQUIREMENT_ID",
            "MISSING_IDEMPOTENCY_KEY",
            "ANONYMITY_VIOLATION",
            "MISSING_CHOREOGRAPHY_REF",
            "MISSING_REQUIREMENT_EVIDENCE",
            "MISSING_TELEMETRY_EVIDENCE",
            "MISSING_TELEMETRY_SIGNAL",
            "MISSING_VERIFICATION_EVIDENCE",
        ):
            self.assertIn(expected, codes)
        # Zero writes on validate_traceability (FP2 = 0 W)
        self.assertEqual(len(store.list_records()), 0)
        self.assertEqual(len(store.list_audit_entries()), 0)

        # Path traversal & nonexistent artifacts fail closed
        traversal_req = self._valid_request(
            choreography_ref="../etc/passwd",
            requirement_ref="/etc/hosts",
            telemetry_ref="prometheus/rules/does-not-exist.rules.yml",
            verification_ref="docs/runbooks/DoesNotExist.md",
            idempotency_key="tr-traversal",
        )
        with self.assertRaises(TraceabilityGapError) as ctx:
            service.process_traceability(traversal_req)
        gap_codes = {issue.code for issue in ctx.exception.report.issues}
        self.assertIn("INVALID_PATH", gap_codes)
        self.assertIn("TELEMETRY_NOT_FOUND", gap_codes)
        self.assertIn("VERIFICATION_NOT_FOUND", gap_codes)
        self.assertEqual(len(store.list_records()), 0)

        # Signal missing inside existing telemetry file
        bad_signal_req = self._valid_request(
            telemetry_signal="NonExistentAlertSignal",
            idempotency_key="tr-bad-signal",
        )
        report_sig = service.validate_traceability(bad_signal_req)
        self.assertIn(
            "SIGNAL_NOT_FOUND_IN_TELEMETRY",
            {issue.code for issue in report_sig.issues},
        )
        report_dict = report_sig.to_dict()
        self.assertFalse(report_dict["complete"])
        self.assertEqual(report_dict["card_id"], "PLT-771")

        # Nonexistent choreography and requirement refs
        missing_refs = self._valid_request(
            choreography_ref="docs/MISSING_README.md",
            requirement_ref="slo/missing-service.yaml",
            verification_ref="../outside.md",
            idempotency_key="tr-missing-refs",
        )
        missing_codes = {
            issue.code for issue in service.validate_traceability(missing_refs).issues
        }
        self.assertIn("CHOREOGRAPHY_REF_NOT_FOUND", missing_codes)
        self.assertIn("REQUIREMENT_NOT_FOUND", missing_codes)
        self.assertIn("INVALID_PATH", missing_codes)

    def test_state_transitions_and_path_safety_guards(self) -> None:
        from observability_traceability.domain import (
            InvalidTraceabilityTransitionError,
            TraceabilityState,
            assert_valid_transition,
            is_safe_repo_relative_path,
            is_valid_actor_role,
        )

        assert_valid_transition(TraceabilityState.DRAFT, TraceabilityState.VALIDATED)
        assert_valid_transition(TraceabilityState.DRAFT, TraceabilityState.REJECTED)
        assert_valid_transition(TraceabilityState.VALIDATED, TraceabilityState.RECORDED)
        assert_valid_transition(TraceabilityState.VALIDATED, TraceabilityState.REJECTED)

        with self.assertRaises(InvalidTraceabilityTransitionError):
            assert_valid_transition(TraceabilityState.DRAFT, TraceabilityState.RECORDED)
        with self.assertRaises(InvalidTraceabilityTransitionError):
            assert_valid_transition(TraceabilityState.RECORDED, TraceabilityState.DRAFT)
        with self.assertRaises(InvalidTraceabilityTransitionError):
            assert_valid_transition(TraceabilityState.REJECTED, TraceabilityState.VALIDATED)

        self.assertTrue(is_safe_repo_relative_path("docs/README.md"))
        for bad_path in (
            "",
            " docs/README.md",
            "/etc/passwd",
            "~/secret",
            "C:\\Windows\\win.ini",
            "docs/../secret",
            "docs/./README.md",
            "docs/a\x00b",
            "docs\\README.md",
        ):
            self.assertFalse(is_safe_repo_relative_path(bad_path), f"Should reject {bad_path!r}")

        self.assertTrue(is_valid_actor_role("owner"))
        self.assertTrue(is_valid_actor_role("sre-lead"))
        self.assertFalse(is_valid_actor_role("Owner"))
        self.assertFalse(is_valid_actor_role("person@domain.com"))

    def test_jsonl_store_persistence_idempotent_reload_and_tamper_detection(self) -> None:
        from observability_traceability.adapters import (
            JsonlIdempotentTraceabilityStore,
            RepoTraceabilityEvidenceAdapter,
            SystemClock,
        )
        from observability_traceability.service import ObservabilityTraceabilityService

        with tempfile.TemporaryDirectory() as tmp:
            store_path = pathlib.Path(tmp) / "audit" / "traceability.jsonl"
            store1 = JsonlIdempotentTraceabilityStore(store_path)
            svc1 = ObservabilityTraceabilityService(
                evidence_repo=RepoTraceabilityEvidenceAdapter(ROOT),
                audit_store=store1,
                clock=SystemClock(),
            )
            req = self._valid_request(idempotency_key="tr-persist-001")
            out1 = svc1.process_traceability(req)
            self.assertFalse(out1.replayed)
            self.assertTrue(store_path.is_file())

            # Reload in a fresh store/service simulating restart -> idempotent replay
            store2 = JsonlIdempotentTraceabilityStore(store_path)
            svc2 = ObservabilityTraceabilityService(
                evidence_repo=RepoTraceabilityEvidenceAdapter(ROOT),
                audit_store=store2,
                clock=SystemClock(),
            )
            out2 = svc2.process_traceability(req)
            self.assertTrue(out2.replayed)
            self.assertEqual(out2.audit_entry.entry_hash, out1.audit_entry.entry_hash)
            self.assertTrue(svc2.verify_audit_chain().valid)

            # Tamper with persisted entry hash -> chain verification fails
            lines = store_path.read_text(encoding="utf-8").splitlines()
            item = json.loads(lines[0])
            item["entry"]["entry_hash"] = "f" * 64
            store_path.write_text(json.dumps(item) + "\n", encoding="utf-8")

            store_tampered = JsonlIdempotentTraceabilityStore(store_path)
            svc_tampered = ObservabilityTraceabilityService(
                evidence_repo=RepoTraceabilityEvidenceAdapter(ROOT),
                audit_store=store_tampered,
                clock=SystemClock(),
            )
            ver = svc_tampered.verify_audit_chain()
            self.assertFalse(ver.valid)
            self.assertTrue(any("tampered entry_hash" in err for err in ver.errors))

            # Sequence & previous_hash tamper check
            item["entry"]["sequence"] = 99
            item["entry"]["previous_hash"] = "a" * 64
            store_path.write_text(json.dumps(item) + "\n", encoding="utf-8")
            svc_seq = ObservabilityTraceabilityService(
                evidence_repo=RepoTraceabilityEvidenceAdapter(ROOT),
                audit_store=JsonlIdempotentTraceabilityStore(store_path),
                clock=SystemClock(),
            )
            ver_seq = svc_seq.verify_audit_chain()
            self.assertFalse(ver_seq.valid)
            self.assertTrue(any("sequence gap" in err for err in ver_seq.errors))
            self.assertTrue(any("broken previous_hash" in err for err in ver_seq.errors))

    def test_audit_repository_and_idempotent_rerun_on_real_and_synthetic_repos(self) -> None:
        service, _ = self._make_service(ROOT)
        first = service.audit_repository(
            card_id="PLT-771",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            choreography_ref="docs/README.md",
            actor_role="owner",
        )
        self.assertTrue(first.complete, f"Unexpected traceability gaps: {first.gap_reports}")
        self.assertGreater(first.recorded_count, 0)
        self.assertEqual(first.replayed_count, 0)
        self.assertTrue(first.chain_verification.valid)

        # Second run on same store replays 100% idempotently
        second = service.audit_repository(
            card_id="PLT-771",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            choreography_ref="docs/README.md",
            actor_role="owner",
        )
        self.assertTrue(second.complete)
        self.assertEqual(second.recorded_count, 0)
        self.assertEqual(second.replayed_count, first.recorded_count)
        self.assertEqual(
            second.chain_verification.head_hash, first.chain_verification.head_hash
        )

        # Synthetic repo with an SLO missing its generated rule and a rule missing its runbook
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "docs").mkdir(parents=True)
            (root / "docs" / "README.md").write_text("# Docs\n", encoding="utf-8")
            (root / "slo").mkdir(parents=True)
            (root / "slo" / "svc-demo.yaml").write_text(
                'version: "prometheus/v1"\n'
                'service: "svc-demo"\n'
                "slos:\n"
                '  - name: "requests-availability"\n'
                "    alerting:\n"
                "      name: SLOAvailabilityBudgetBurn\n"
                "      annotations:\n"
                '        runbook_url: "https://example.invalid/docs/runbooks/MissingRunbook.md"\n',
                encoding="utf-8",
            )
            (root / "prometheus" / "rules").mkdir(parents=True)
            (root / "prometheus" / "rules" / "demo.rules.yml").write_text(
                "groups:\n"
                "  - name: demo\n"
                "    rules:\n"
                "      - alert: OrphanAlert\n"
                "        expr: up == 0\n",
                encoding="utf-8",
            )
            syn_service, _ = self._make_service(root)
            syn_summary = syn_service.audit_repository(
                card_id="PLT-771",
                use_case_id="UC-BA-01",
                feature_set_id="BA-FS-01",
                feature_id="BA-F01",
                choreography_ref="docs/README.md",
                actor_role="owner",
            )
            self.assertFalse(syn_summary.complete)
            self.assertEqual(len(syn_summary.gap_reports), 2)

    def test_twelve_factor_config_logging_and_cli_branches(self) -> None:
        from observability_traceability.config import TraceabilityConfig, emit_traceability_log

        cfg = TraceabilityConfig.from_env(
            {
                "FBX_REPO_ROOT": str(ROOT),
                "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                "FBX_CARD_ID": "PLT-771",
                "FBX_ACTOR_ROLE": "sre-lead",
                "FBX_STRICT_ANONYMITY": "true",
            }
        )
        self.assertEqual(cfg.repo_root, ROOT.resolve())
        self.assertEqual(cfg.card_id, "PLT-771")
        self.assertEqual(cfg.actor_role, "sre-lead")
        self.assertTrue(cfg.strict_anonymity)
        self.assertIsNone(cfg.audit_store_path)

        buf = io.StringIO()
        with redirect_stdout(buf):
            emit_traceability_log(
                event="traceability.test",
                card_id="PLT-771",
                requirement_id="REQ-001",
                outcome="OK",
                entry_hash="0" * 64,
                details={"replayed": False},
            )
        parsed = json.loads(buf.getvalue().strip())
        self.assertEqual(parsed["card_id"], "PLT-771")
        self.assertEqual(parsed["outcome"], "OK")
        self.assertEqual(parsed["details"]["replayed"], False)

        # CLI succeeds on real repo with --json-log and JSONL store
        with tempfile.TemporaryDirectory() as tmp:
            store_file = pathlib.Path(tmp) / "traceability.jsonl"
            env = os.environ.copy()
            env.update(
                {
                    "FBX_REPO_ROOT": str(ROOT),
                    "FBX_AUDIT_STORE_PATH": str(store_file),
                }
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "validate" / "observability_traceability_check.py"),
                    "--json-log",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("traceability-audit: OK", proc.stdout)
            self.assertTrue(store_file.is_file())

            # Empty repo fails closed with exit code 1
            empty_dir = pathlib.Path(tmp) / "empty"
            empty_dir.mkdir()
            env_empty = os.environ.copy()
            env_empty["FBX_REPO_ROOT"] = str(empty_dir)
            env_empty.pop("FBX_AUDIT_STORE_PATH", None)
            proc_fail = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "validate" / "observability_traceability_check.py"),
                ],
                env=env_empty,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_fail.returncode, 1)
            self.assertIn("traceability-audit: FAIL", proc_fail.stderr)


if __name__ == "__main__":
    unittest.main()
