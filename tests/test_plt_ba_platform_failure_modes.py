"""Gherkin acceptance and unit tests for PLT-769 failure mode & continuity idempotency."""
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
    / "plt_ba_platform_failure_modes_followup_2.feature"
)


class TestPlt769GherkinAcceptance(unittest.TestCase):
    """Execute PLT-769 Gherkin specification scenarios end-to-end."""

    def test_gherkin_feature_tags_and_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in ("@PLT-769", "@UC-BA-01", "@BA-FS-01", "@BA-F01", "@ba-mvp", "@p0", "@happy", "@negative"):
            self.assertIn(tag, text)
        executed = gherkin_steps.run_feature_file(FEATURE_FILE)
        self.assertEqual(len(executed), 2)
        self.assertEqual(len(executed[0][1]), 3)
        self.assertEqual(len(executed[1][1]), 3)


class TestPlt769FailureModeContinuityIdempotency(unittest.TestCase):
    """Unit and integration tests for FP1/FP2, idempotency, persistence, config, and CLI."""

    def _make_service(self, repo_root: pathlib.Path | None = None, store=None):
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
            ),
            audit_store,
        )

    def _valid_request(self, **overrides):
        from failure_mode_continuity.domain import FailureModeReviewRequest

        payload = {
            "card_id": "PLT-769",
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
            "idempotency_key": "fm-001",
        }
        payload.update(overrides)
        return FailureModeReviewRequest(**payload)

    def test_fp1_idempotent_replay_and_conflict_rejection(self) -> None:
        from failure_mode_continuity.domain import IdempotencyConflictError

        service, store = self._make_service()
        req = self._valid_request()

        out1 = service.process_review(req)
        out2 = service.process_review(req)
        out3 = service.process_review(req)

        self.assertFalse(out1.replayed)
        self.assertTrue(out2.replayed)
        self.assertTrue(out3.replayed)
        self.assertEqual(out2.audit_entry.entry_hash, out1.audit_entry.entry_hash)
        self.assertEqual(len(store.list_records()), 1)
        self.assertEqual(len(store.list_audit_entries()), 1)

        # Conflicting payload with same idempotency key fails closed with zero state corruption
        conflict_req = self._valid_request(rto_seconds=1800)
        with self.assertRaises(IdempotencyConflictError):
            service.process_review(conflict_req)
        self.assertEqual(len(store.list_records()), 1)
        self.assertEqual(len(store.list_audit_entries()), 1)

        # Second distinct failure mode links cleanly to previous hash
        drill_req = self._valid_request(
            failure_mode_id="FM-DRILL-AZ-001",
            detection_ref="slo/svc-ln-loan-lifecycle.yaml",
            detection_signal="requests-availability",
            recovery_ref="scripts/operations/drills/run-drill-c-az-disruption.sh",
            rto_seconds=600,
            idempotency_key="fm-002",
        )
        out_drill = service.process_review(drill_req)
        self.assertEqual(out_drill.audit_entry.sequence, 2)
        self.assertEqual(out_drill.audit_entry.previous_hash, out1.audit_entry.entry_hash)
        self.assertTrue(service.verify_audit_chain().valid)

    def test_fp2_architecture_gap_validation_fails_closed(self) -> None:
        from failure_mode_continuity.domain import ArchitectureGapError

        service, store = self._make_service()
        service.process_review(self._valid_request())

        bad_cases = [
            (self._valid_request(detection_ref="", idempotency_key="b-1"), "MISSING_DETECTION_EVIDENCE"),
            (self._valid_request(detection_signal=" ", idempotency_key="b-2"), "MISSING_DETECTION_SIGNAL"),
            (self._valid_request(recovery_ref="", idempotency_key="b-3"), "MISSING_RECOVERY_EVIDENCE"),
            (
                self._valid_request(detection_ref="prometheus/rules/missing.rules.yml", idempotency_key="b-4"),
                "DETECTION_NOT_FOUND",
            ),
            (
                self._valid_request(detection_signal="NonExistentAlert", idempotency_key="b-5"),
                "SIGNAL_NOT_FOUND_IN_DETECTION",
            ),
            (
                self._valid_request(recovery_ref="docs/runbooks/Missing.md", idempotency_key="b-6"),
                "RECOVERY_NOT_FOUND",
            ),
            (
                self._valid_request(detection_ref="../outside.yml", recovery_ref="../outside.md", idempotency_key="b-7"),
                "INVALID_PATH",
            ),
            (
                self._valid_request(choreography_ref="docs/NO_SUCH_DOC.md", idempotency_key="b-8"),
                "CHOREOGRAPHY_REF_NOT_FOUND",
            ),
            (
                self._valid_request(choreography_ref="../escape.md", idempotency_key="b-9"),
                "INVALID_PATH",
            ),
            (
                self._valid_request(rto_seconds=0, idempotency_key="b-10"),
                "INVALID_RTO",
            ),
            (
                self._valid_request(actor_role="user@example.invalid", idempotency_key="b-11"),
                "ANONYMITY_VIOLATION",
            ),
            (
                self._valid_request(
                    card_id="",
                    use_case_id="",
                    feature_set_id="",
                    feature_id="",
                    failure_mode_id="",
                    choreography_ref="",
                    idempotency_key="",
                ),
                "MISSING_CHOREOGRAPHY_REF",
            ),
        ]

        for bad_req, expected_code in bad_cases:
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(ArchitectureGapError) as ctx:
                    service.process_review(bad_req)
                codes = {issue.code for issue in ctx.exception.report.issues}
                self.assertIn(expected_code, codes)
                self.assertFalse(ctx.exception.report.complete)
                self.assertFalse(ctx.exception.report.to_dict()["complete"])
                self.assertEqual(len(store.list_records()), 1)
                self.assertEqual(len(store.list_audit_entries()), 1)

    def test_state_transitions_and_path_safety_guards(self) -> None:
        from failure_mode_continuity.domain import (
            InvalidReviewTransitionError,
            ReviewState,
            assert_valid_transition,
            is_safe_repo_relative_path,
        )

        assert_valid_transition(ReviewState.DRAFT, ReviewState.VALIDATED)
        assert_valid_transition(ReviewState.VALIDATED, ReviewState.RECORDED)
        assert_valid_transition(ReviewState.DRAFT, ReviewState.REJECTED)
        with self.assertRaises(InvalidReviewTransitionError):
            assert_valid_transition(ReviewState.DRAFT, ReviewState.RECORDED)
        with self.assertRaises(InvalidReviewTransitionError):
            assert_valid_transition(ReviewState.RECORDED, ReviewState.DRAFT)

        for bad_path in ("", " docs/README.md", "docs\\a.md", "/etc/hosts", "~/a", "C:a", "a/../b"):
            self.assertFalse(is_safe_repo_relative_path(bad_path))
        self.assertTrue(is_safe_repo_relative_path("docs/README.md"))

    def test_jsonl_store_persistence_idempotent_reload_and_tamper_detection(self) -> None:
        from failure_mode_continuity.adapters import JsonlIdempotentAuditStore
        from failure_mode_continuity.domain import GENESIS_HASH, ContinuityAuditEntry, ReviewState

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "continuity" / "audit.jsonl"
            store = JsonlIdempotentAuditStore(store_path)
            service, _ = self._make_service(store=store)

            req = self._valid_request()
            out1 = service.process_review(req)
            self.assertTrue(store_path.is_file())

            # Reload from disk and verify idempotent replay across restarts
            reloaded_store = JsonlIdempotentAuditStore(store_path)
            reloaded_service, _ = self._make_service(store=reloaded_store)
            replayed = reloaded_service.process_review(req)
            self.assertTrue(replayed.replayed)
            self.assertEqual(replayed.audit_entry.entry_hash, out1.audit_entry.entry_hash)
            self.assertEqual(len(reloaded_store.list_audit_entries()), 1)
            self.assertTrue(reloaded_service.verify_audit_chain().valid)

            # Sequence guard and atomic write failure cleanup
            bad_entry = ContinuityAuditEntry(
                sequence=99,
                previous_hash="f" * 64,
                timestamp_utc="2026-12-30T00:00:00Z",
                card_id="PLT-769",
                failure_mode_id="FM-BAD",
                from_state=ReviewState.VALIDATED,
                to_state=ReviewState.RECORDED,
                choreography_ref="docs/README.md",
                detection_ref="prometheus/rules/kafka-outbox.rules.yml",
                detection_signal="OutboxRelayStalled",
                recovery_ref="docs/runbooks/OutboxRelayStalled.md",
                actor_role="owner",
                idempotency_key="bad-seq",
                entry_hash=GENESIS_HASH,
            )
            with self.assertRaises(RuntimeError):
                reloaded_store.commit_atomic("bad-seq", "abc", out1.record, bad_entry)

            jstore2 = JsonlIdempotentAuditStore(pathlib.Path(tmpdir) / "rollback.jsonl")
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    jstore2.commit_atomic("k1", "d1", out1.record, out1.audit_entry)
            self.assertEqual(len(jstore2.list_audit_entries()), 0)

            # Tamper detection on persisted file
            lines = store_path.read_text(encoding="utf-8").splitlines()
            rec = json.loads(lines[0])
            rec["entry"]["recovery_ref"] = "docs/runbooks/Tampered.md"
            lines[0] = json.dumps(rec, sort_keys=True)
            store_path.write_text("\n".join(lines) + "\n\n", encoding="utf-8")

            tampered_store = JsonlIdempotentAuditStore(store_path)
            tampered_store._entries.append(bad_entry)
            tampered_service, _ = self._make_service(store=tampered_store)
            verification = tampered_service.verify_audit_chain()
            self.assertFalse(verification.valid)
            self.assertTrue(any("tampered entry_hash" in e for e in verification.errors))
            self.assertTrue(any("sequence gap" in e for e in verification.errors))
            self.assertTrue(any("broken previous_hash" in e for e in verification.errors))

    def test_audit_repository_and_idempotent_rerun_on_real_and_synthetic_repos(self) -> None:
        service, store = self._make_service()
        summary1 = service.audit_repository(
            card_id="PLT-769",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            choreography_ref="docs/README.md",
            actor_role="owner",
            default_rto_seconds=900,
        )
        self.assertTrue(summary1.complete, f"Unexpected gaps: {summary1.gap_reports}")
        self.assertGreaterEqual(summary1.recorded_count, 35)
        self.assertEqual(summary1.replayed_count, 0)

        # Second identical repository audit must replay 100% idempotently with 0 new audit entries
        summary2 = service.audit_repository(
            card_id="PLT-769",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            choreography_ref="docs/README.md",
            actor_role="owner",
            default_rto_seconds=900,
        )
        self.assertTrue(summary2.complete)
        self.assertEqual(summary2.recorded_count, 0)
        self.assertEqual(summary2.replayed_count, summary1.recorded_count)
        self.assertEqual(len(store.list_audit_entries()), summary1.recorded_count)

        # Synthetic repo with an alert lacking a recovery runbook -> reported as architecture gap
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            (repo / "docs" / "runbooks").mkdir(parents=True)
            (repo / "prometheus" / "rules").mkdir(parents=True)
            (repo / "deploy" / "kustomize" / "base" / "loki-rules").mkdir(parents=True)
            (repo / "docs" / "README.md").write_text("# Docs\n", encoding="utf-8")
            (repo / "deploy" / "kustomize" / "base" / "loki-rules" / "kustomization.yaml").write_text(
                "resources: []\n", encoding="utf-8"
            )
            (repo / "prometheus" / "rules" / "gap.rules.yml").write_text(
                "groups:\n"
                "  - name: g\n"
                "    rules:\n"
                "      - alert: OrphanAlert\n"
                "        expr: up == 0\n",
                encoding="utf-8",
            )
            synth_service, _ = self._make_service(repo_root=repo)
            synth_summary = synth_service.audit_repository(
                card_id="PLT-769",
                use_case_id="UC-BA-01",
                feature_set_id="BA-FS-01",
                feature_id="BA-F01",
                choreography_ref="docs/README.md",
                actor_role="owner",
                default_rto_seconds=900,
            )
            self.assertFalse(synth_summary.complete)
            self.assertEqual(len(synth_summary.gap_reports), 1)
            self.assertFalse(synth_service.evidence_repo.signal_exists("docs/README.md", ""))
            self.assertFalse(synth_service.evidence_repo.signal_exists("docs/missing.md", "x"))
            self.assertTrue(synth_service.evidence_repo.signal_exists("docs/README.md", "Docs"))
            self.assertIsNone(synth_service.evidence_repo._resolve_confined("../outside"))

    def test_twelve_factor_config_logging_and_cli_branches(self) -> None:
        from failure_mode_continuity.config import ContinuityConfig, emit_continuity_log
        from scripts.validate import failure_mode_continuity_check as cli

        cfg = ContinuityConfig.from_env({"FBX_REPO_ROOT": str(ROOT), "FBX_DEFAULT_RTO_SECONDS": "600"})
        self.assertEqual(cfg.default_rto_seconds, 600)
        self.assertTrue(cfg.strict_anonymity)
        cfg_bool = ContinuityConfig.from_env({"FBX_STRICT_ANONYMITY": "false"})
        self.assertFalse(cfg_bool.strict_anonymity)

        log_buf = io.StringIO()
        with redirect_stdout(log_buf):
            emit_continuity_log(
                event="continuity.recorded",
                card_id="PLT-769",
                failure_mode_id="FM-1",
                outcome="RECORDED",
                entry_hash="abc",
                details={"replayed": False},
            )
        parsed = json.loads(log_buf.getvalue().strip())
        self.assertEqual(parsed["event"], "continuity.recorded")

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
            self.assertIn("continuity-audit: OK", out_buf.getvalue())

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
            self.assertIn("no failure modes discovered", err_buf.getvalue())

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
            self.assertIn("continuity-audit: FAIL", err_buf2.getvalue())

        cli_path = ROOT / "scripts" / "validate" / "failure_mode_continuity_check.py"
        proc = subprocess.run(
            [sys.executable, str(cli_path)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("continuity-audit: OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
