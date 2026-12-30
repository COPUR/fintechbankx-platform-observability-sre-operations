"""Gherkin acceptance and unit tests for PLT-796 failure mode & continuity input validation."""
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
    / "plt_ba_platform_failure_modes_followup_8.feature"
)


class TestPlt796GherkinAcceptance(unittest.TestCase):
    """Execute PLT-796 Gherkin specification scenarios end-to-end."""

    def test_gherkin_feature_tags_and_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in (
            "@PLT-796",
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
        self.assertEqual(len(executed[0][1]), 4)
        self.assertEqual(len(executed[1][1]), 4)


class TestPlt796InputValidation(unittest.TestCase):
    """Unit and integration tests for strict fail-closed input validation."""

    def _make_service(
        self,
        repo_root: pathlib.Path | None = None,
        store=None,
        strict_anonymity: bool = True,
        max_rto_seconds: int = 86400 * 30,
    ):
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
                max_rto_seconds=max_rto_seconds,
            ),
            audit_store,
        )

    def _valid_payload(self, **overrides):
        payload = {
            "card_id": "PLT-796",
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
            "idempotency_key": "fm-val-001",
        }
        payload.update(overrides)
        return payload

    def test_parse_review_request_accepts_valid_and_rejects_malformed_payloads(self) -> None:
        from failure_mode_continuity.domain import (
            DEFAULT_MAX_RTO_SECONDS,
            MAX_IDEMPOTENCY_KEY_LENGTH,
            MAX_IDENTIFIER_LENGTH,
            MAX_PATH_LENGTH,
            InputValidationError,
            has_control_characters,
            is_valid_idempotency_key,
            is_valid_identifier,
            is_valid_rto_seconds,
            parse_review_request,
        )

        # Helper predicates
        self.assertTrue(has_control_characters("bad\nline"))
        self.assertTrue(has_control_characters("bad\x00null"))
        self.assertTrue(has_control_characters("bad\x7fdel"))
        self.assertFalse(has_control_characters("PLT-796"))
        self.assertTrue(is_valid_identifier("FM-PROM-service-health.rules-ServiceAllInstancesDown"))
        self.assertFalse(is_valid_identifier(""))
        self.assertFalse(is_valid_identifier("bad id with spaces"))
        self.assertFalse(is_valid_identifier("a" * (MAX_IDENTIFIER_LENGTH + 1)))
        self.assertTrue(is_valid_idempotency_key("PLT-796:continuity:FM-1"))
        self.assertFalse(is_valid_idempotency_key("bad key;rm"))
        self.assertFalse(is_valid_idempotency_key("k" * (MAX_IDEMPOTENCY_KEY_LENGTH + 1)))
        self.assertTrue(is_valid_rto_seconds(900))
        self.assertFalse(is_valid_rto_seconds(True))
        self.assertFalse(is_valid_rto_seconds(False))
        self.assertFalse(is_valid_rto_seconds(0))
        self.assertFalse(is_valid_rto_seconds(DEFAULT_MAX_RTO_SECONDS + 1))

        # Valid payload parses cleanly
        req = parse_review_request(self._valid_payload())
        self.assertEqual(req.card_id, "PLT-796")
        self.assertEqual(req.rto_seconds, 900)

        # Non-mapping root payload fails closed
        for raw in (None, [], "string", 42):
            with self.subTest(raw=raw):
                with self.assertRaises(InputValidationError) as exc_ctx:
                    parse_review_request(raw)
                codes = {i.code for i in exc_ctx.exception.report.issues}
                self.assertIn("INVALID_PAYLOAD_TYPE", codes)
                self.assertFalse(exc_ctx.exception.report.valid)
                self.assertFalse(exc_ctx.exception.report.to_dict()["valid"])

        # Missing required fields and unknown extra fields fail closed
        partial = self._valid_payload()
        del partial["recovery_ref"]
        partial["unexpected_field"] = "inject"
        with self.assertRaises(InputValidationError) as exc_ctx:
            parse_review_request(partial)
        codes = {i.code for i in exc_ctx.exception.report.issues}
        self.assertIn("MISSING_FIELD", codes)
        self.assertIn("UNKNOWN_FIELD", codes)

        # Field-level malformed cases
        bad_payloads = [
            (self._valid_payload(rto_seconds=True), "INVALID_FIELD_TYPE"),
            (self._valid_payload(rto_seconds=False), "INVALID_FIELD_TYPE"),
            (self._valid_payload(rto_seconds="900"), "INVALID_FIELD_TYPE"),
            (self._valid_payload(rto_seconds=3.5), "INVALID_FIELD_TYPE"),
            (self._valid_payload(rto_seconds=0), "RTO_OUT_OF_RANGE"),
            (self._valid_payload(rto_seconds=-10), "RTO_OUT_OF_RANGE"),
            (
                self._valid_payload(rto_seconds=DEFAULT_MAX_RTO_SECONDS + 1),
                "RTO_OUT_OF_RANGE",
            ),
            (self._valid_payload(card_id=123), "INVALID_FIELD_TYPE"),
            (self._valid_payload(card_id=""), "EMPTY_FIELD"),
            (self._valid_payload(card_id=" PLT-796 "), "UNTRIMMED_WHITESPACE"),
            (self._valid_payload(card_id="PLT-796\nINJECT"), "CONTROL_CHARACTER_FORBIDDEN"),
            (
                self._valid_payload(card_id="A" * (MAX_IDENTIFIER_LENGTH + 1)),
                "FIELD_TOO_LONG",
            ),
            (
                self._valid_payload(failure_mode_id="FM bad;drop"),
                "INVALID_IDENTIFIER_FORMAT",
            ),
            (
                self._valid_payload(idempotency_key="bad key with space"),
                "INVALID_IDEMPOTENCY_KEY",
            ),
            (
                self._valid_payload(idempotency_key="k" * (MAX_IDEMPOTENCY_KEY_LENGTH + 1)),
                "FIELD_TOO_LONG",
            ),
            (
                self._valid_payload(detection_ref="docs/" + "a" * MAX_PATH_LENGTH + ".md"),
                "FIELD_TOO_LONG",
            ),
            (self._valid_payload(detection_ref="../outside.yml"), "INVALID_PATH"),
            (self._valid_payload(actor_role="user@example.invalid"), "ANONYMITY_VIOLATION"),
            (self._valid_payload(actor_role=""), "EMPTY_FIELD"),
        ]
        for bad_payload, expected_code in bad_payloads:
            with self.subTest(expected_code=expected_code, bad_payload=bad_payload):
                with self.assertRaises(InputValidationError) as exc_ctx:
                    parse_review_request(bad_payload)
                codes = {i.code for i in exc_ctx.exception.report.issues}
                self.assertIn(expected_code, codes)

    def test_direct_malformed_request_and_service_guards_fail_closed(self) -> None:
        from failure_mode_continuity.domain import (
            DEFAULT_MAX_RTO_SECONDS,
            MAX_IDEMPOTENCY_KEY_LENGTH,
            MAX_IDENTIFIER_LENGTH,
            MAX_PATH_LENGTH,
            ArchitectureGapError,
            FailureModeReviewRequest,
            InputValidationError,
            validate_review_request_input,
        )

        with self.assertRaises(InputValidationError):
            self._make_service(max_rto_seconds=0)
        with self.assertRaises(InputValidationError):
            self._make_service(max_rto_seconds=True)  # type: ignore[arg-type]

        service, store = self._make_service()
        # Direct construction bypassing parse_review_request with malformed values
        malformed_direct = FailureModeReviewRequest(
            card_id="PLT-796\nINJECT",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            failure_mode_id="A" * (MAX_IDENTIFIER_LENGTH + 5),
            choreography_ref="docs/README.md",
            detection_ref="prometheus/rules/" + "x" * MAX_PATH_LENGTH + ".yml",
            detection_signal="OutboxRelayStalled",
            recovery_ref="docs/runbooks/OutboxRelayStalled.md",
            rto_seconds=True,  # type: ignore[arg-type]
            actor_role="owner",
            idempotency_key="k" * (MAX_IDEMPOTENCY_KEY_LENGTH + 5),
        )
        input_report = validate_review_request_input(malformed_direct)
        self.assertFalse(input_report.valid)
        input_codes = {i.code for i in input_report.issues}
        self.assertIn("CONTROL_CHARACTER_FORBIDDEN", input_codes)
        self.assertIn("FIELD_TOO_LONG", input_codes)
        self.assertIn("INVALID_FIELD_TYPE", input_codes)

        with self.assertRaises(ArchitectureGapError) as exc_ctx:
            service.process_review(malformed_direct)
        gap_codes = {i.code for i in exc_ctx.exception.report.issues}
        self.assertIn("CONTROL_CHARACTER_FORBIDDEN", gap_codes)
        self.assertIn("FIELD_TOO_LONG", gap_codes)
        self.assertIn("INVALID_RTO", gap_codes)
        self.assertEqual(len(store.list_records()), 0)
        self.assertEqual(len(store.list_audit_entries()), 0)

        # Excessive RTO and non-string field passed directly never raise AttributeError
        non_str_direct = FailureModeReviewRequest(
            card_id=123,  # type: ignore[arg-type]
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            failure_mode_id="FM-1",
            choreography_ref="docs/README.md",
            detection_ref="prometheus/rules/kafka-outbox.rules.yml",
            detection_signal="OutboxRelayStalled",
            recovery_ref="docs/runbooks/OutboxRelayStalled.md",
            rto_seconds=DEFAULT_MAX_RTO_SECONDS + 100,
            actor_role="owner",
            idempotency_key="fm-nonstr-001",
        )
        with self.assertRaises(ArchitectureGapError) as exc_ctx2:
            service.process_review(non_str_direct)
        gap_codes2 = {i.code for i in exc_ctx2.exception.report.issues}
        self.assertIn("INVALID_FIELD_TYPE", gap_codes2)
        self.assertIn("RTO_OUT_OF_RANGE", gap_codes2)
        self.assertEqual(len(store.list_records()), 0)

    def test_service_raw_payload_validation_and_atomic_processing(self) -> None:
        from failure_mode_continuity.domain import InputValidationError

        service, store = self._make_service()
        valid_payload = self._valid_payload()

        # FP2 raw validation performs zero state writes
        report = service.validate_raw_review_payload(valid_payload)
        self.assertTrue(report.complete)
        self.assertEqual(len(store.list_records()), 0)
        self.assertEqual(len(store.list_audit_entries()), 0)

        # Schema-valid payload with missing recovery artifact returns incomplete report (0 W)
        gap_report = service.validate_raw_review_payload(
            self._valid_payload(recovery_ref="docs/runbooks/DoesNotExist.md")
        )
        self.assertFalse(gap_report.complete)
        self.assertIn("RECOVERY_NOT_FOUND", {i.code for i in gap_report.issues})
        self.assertEqual(len(store.list_records()), 0)

        # FP1 raw processing commits atomically and replays idempotently
        out1 = service.process_raw_review_payload(valid_payload)
        out2 = service.process_raw_review_payload(valid_payload)
        self.assertFalse(out1.replayed)
        self.assertTrue(out2.replayed)
        self.assertEqual(len(store.list_records()), 1)
        self.assertEqual(len(store.list_audit_entries()), 1)
        head_before = store.head_hash()

        # Malformed payload fails closed with zero state corruption
        with self.assertRaises(InputValidationError):
            service.process_raw_review_payload(
                self._valid_payload(extra_key="bad", idempotency_key="fm-val-002")
            )
        self.assertEqual(len(store.list_records()), 1)
        self.assertEqual(len(store.list_audit_entries()), 1)
        self.assertEqual(store.head_hash(), head_before)

    def test_twelve_factor_config_validation_and_cli_validate_request(self) -> None:
        from failure_mode_continuity.config import ContinuityConfig
        from failure_mode_continuity.domain import InputValidationError
        from scripts.validate import failure_mode_continuity_check as cli

        cfg = ContinuityConfig.from_env(
            {
                "FBX_REPO_ROOT": str(ROOT),
                "FBX_DEFAULT_RTO_SECONDS": "600",
                "FBX_MAX_RTO_SECONDS": "3600",
                "FBX_STRICT_ANONYMITY": "true",
            }
        )
        self.assertEqual(cfg.default_rto_seconds, 600)
        self.assertEqual(cfg.max_rto_seconds, 3600)

        for bad_env in (
            {"FBX_DEFAULT_RTO_SECONDS": "not-an-int"},
            {"FBX_DEFAULT_RTO_SECONDS": "0"},
            {"FBX_MAX_RTO_SECONDS": "-1"},
            {"FBX_MAX_RTO_SECONDS": "abc"},
            {"FBX_DEFAULT_RTO_SECONDS": "5000", "FBX_MAX_RTO_SECONDS": "3600"},
            {"FBX_STRICT_ANONYMITY": "maybe"},
        ):
            with self.subTest(bad_env=bad_env):
                with self.assertRaises(InputValidationError):
                    ContinuityConfig.from_env(bad_env)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = pathlib.Path(tmpdir)
            valid_file = tmp / "valid-request.json"
            valid_file.write_text(json.dumps(self._valid_payload()), encoding="utf-8")

            out_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {"FBX_REPO_ROOT": str(ROOT), "FBX_AUDIT_STORE_PATH": "", "FBX_AUDIT_EXPORT_PATH": ""},
                clear=False,
            ), redirect_stdout(out_buf):
                rc_ok = cli.main(["--validate-request", str(valid_file)])
            self.assertEqual(rc_ok, 0)
            self.assertIn("input-validation: OK", out_buf.getvalue())

            # Subprocess execution of --validate-request
            cli_path = ROOT / "scripts" / "validate" / "failure_mode_continuity_check.py"
            proc = subprocess.run(
                [sys.executable, str(cli_path), "--validate-request", str(valid_file)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            self.assertIn("input-validation: OK", proc.stdout)

            # Schema-malformed JSON request fails closed
            bad_schema_file = tmp / "bad-schema.json"
            bad_schema_file.write_text(
                json.dumps(self._valid_payload(rto_seconds=True, unknown="x")),
                encoding="utf-8",
            )
            err_schema = io.StringIO()
            with mock.patch.dict(
                os.environ, {"FBX_REPO_ROOT": str(ROOT)}, clear=False
            ), mock.patch("sys.stderr", err_schema):
                rc_schema = cli.main(["--validate-request", str(bad_schema_file)])
            self.assertEqual(rc_schema, 1)
            self.assertIn("input-validation: FAIL", err_schema.getvalue())
            self.assertIn("UNKNOWN_FIELD", err_schema.getvalue())

            # Missing evidence JSON request fails closed
            bad_gap_file = tmp / "bad-gap.json"
            bad_gap_file.write_text(
                json.dumps(self._valid_payload(recovery_ref="docs/runbooks/Missing.md")),
                encoding="utf-8",
            )
            err_gap = io.StringIO()
            with mock.patch.dict(
                os.environ, {"FBX_REPO_ROOT": str(ROOT)}, clear=False
            ), mock.patch("sys.stderr", err_gap):
                rc_gap = cli.main(["--validate-request", str(bad_gap_file)])
            self.assertEqual(rc_gap, 1)
            self.assertIn("RECOVERY_NOT_FOUND", err_gap.getvalue())

            # Corrupt JSON file and missing file fail closed
            corrupt_file = tmp / "corrupt.json"
            corrupt_file.write_text("{broken-json", encoding="utf-8")
            err_corrupt = io.StringIO()
            with mock.patch("sys.stderr", err_corrupt):
                rc_corrupt = cli.main(["--validate-request", str(corrupt_file)])
            self.assertEqual(rc_corrupt, 1)
            self.assertIn("input-validation: FAIL", err_corrupt.getvalue())

            err_missing = io.StringIO()
            with mock.patch("sys.stderr", err_missing):
                rc_missing = cli.main(["--validate-request", str(tmp / "missing.json")])
            self.assertEqual(rc_missing, 1)
            self.assertIn("input-validation: FAIL", err_missing.getvalue())

            # Invalid env config fails closed in CLI main()
            err_cfg = io.StringIO()
            with mock.patch.dict(
                os.environ, {"FBX_DEFAULT_RTO_SECONDS": "not-a-number"}, clear=False
            ), mock.patch("sys.stderr", err_cfg):
                rc_cfg = cli.main([])
            self.assertEqual(rc_cfg, 1)
            self.assertIn("continuity-config: FAIL", err_cfg.getvalue())


if __name__ == "__main__":
    unittest.main()
