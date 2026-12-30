"""Gherkin acceptance and unit tests for PLT-797 observability traceability input validation."""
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
    / "plt_ba_observability_traceability_followup_9.feature"
)


class TestPlt797GherkinAcceptance(unittest.TestCase):
    """Execute PLT-797 Gherkin specification scenarios end-to-end."""

    def test_gherkin_feature_tags_and_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in (
            "@PLT-797",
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


class TestPlt797InputValidation(unittest.TestCase):
    """Unit and integration tests for strict fail-closed traceability input validation."""

    def _make_service(
        self,
        repo_root: pathlib.Path | None = None,
        store=None,
        strict_anonymity: bool = True,
    ):
        from observability_traceability.adapters import (
            InMemoryAuditStore,
            RepoEvidenceAdapter,
            SystemClock,
        )
        from observability_traceability.service import ObservabilityTraceabilityService

        audit_store = store if store is not None else InMemoryAuditStore()
        evidence = RepoEvidenceAdapter(repo_root or ROOT)
        return (
            ObservabilityTraceabilityService(
                evidence_repo=evidence,
                audit_store=audit_store,
                clock=SystemClock(),
                strict_anonymity=strict_anonymity,
            ),
            audit_store,
        )

    def _valid_payload(self, **overrides):
        payload = {
            "card_id": "PLT-797",
            "use_case_id": "UC-BA-01",
            "feature_set_id": "BA-FS-01",
            "feature_id": "BA-F01",
            "requirement_id": "REQ-OBS-SLO-LEDGER-AVAIL",
            "choreography_ref": "docs/README.md",
            "source": "slo/svc-acc-accounts-ledger.yaml",
            "indicator": "requests-availability",
            "runbook_ref": "docs/runbooks/SLOAvailabilityBudgetBurn.md",
            "actor_role": "owner",
            "idempotency_key": "obs-val-001",
        }
        payload.update(overrides)
        return payload

    def test_parse_traceability_request_accepts_valid_and_rejects_malformed_payloads(self) -> None:
        from observability_traceability.domain import (
            MAX_IDEMPOTENCY_KEY_LENGTH,
            MAX_IDENTIFIER_LENGTH,
            MAX_INDICATOR_LENGTH,
            MAX_PATH_LENGTH,
            TraceabilityInputError,
            has_control_characters,
            is_valid_idempotency_key,
            is_valid_identifier,
            parse_traceability_request,
        )

        # Helper predicates
        self.assertTrue(has_control_characters("bad\nline"))
        self.assertTrue(has_control_characters("bad\x00null"))
        self.assertTrue(has_control_characters("bad\x7fdel"))
        self.assertFalse(has_control_characters("PLT-797"))
        self.assertTrue(is_valid_identifier("REQ-OBS-SLO-LEDGER-AVAIL"))
        self.assertFalse(is_valid_identifier(""))
        self.assertFalse(is_valid_identifier("bad id with space"))
        self.assertFalse(is_valid_identifier("a" * (MAX_IDENTIFIER_LENGTH + 1)))
        self.assertTrue(is_valid_idempotency_key("PLT-797:audit:1:REQ-OBS-1"))
        self.assertFalse(is_valid_idempotency_key("bad key;rm"))
        self.assertFalse(is_valid_idempotency_key("k" * (MAX_IDEMPOTENCY_KEY_LENGTH + 1)))

        # Valid payloads (with runbook_ref, with runbook_ref=None, and with runbook_ref omitted)
        req1 = parse_traceability_request(self._valid_payload())
        self.assertEqual(req1.card_id, "PLT-797")
        self.assertEqual(req1.runbook_ref, "docs/runbooks/SLOAvailabilityBudgetBurn.md")

        req_none = parse_traceability_request(self._valid_payload(runbook_ref=None))
        self.assertIsNone(req_none.runbook_ref)

        omitted = self._valid_payload()
        del omitted["runbook_ref"]
        req_omitted = parse_traceability_request(omitted)
        self.assertIsNone(req_omitted.runbook_ref)

        # Non-mapping root payload fails closed
        for raw in (None, [], "string", 42):
            with self.subTest(raw=raw):
                with self.assertRaises(TraceabilityInputError) as exc_ctx:
                    parse_traceability_request(raw)
                codes = {i.code for i in exc_ctx.exception.report.issues}
                self.assertIn("INVALID_PAYLOAD_TYPE", codes)
                self.assertFalse(exc_ctx.exception.report.valid)
                self.assertFalse(exc_ctx.exception.report.to_dict()["valid"])

        # Missing required fields and unknown extra fields fail closed
        partial = self._valid_payload()
        del partial["source"]
        partial["unexpected_field"] = "inject"
        with self.assertRaises(TraceabilityInputError) as exc_ctx:
            parse_traceability_request(partial)
        codes = {i.code for i in exc_ctx.exception.report.issues}
        self.assertIn("MISSING_FIELD", codes)
        self.assertIn("UNKNOWN_FIELD", codes)

        # Field-level malformed cases
        bad_payloads = [
            (self._valid_payload(card_id=123), "INVALID_FIELD_TYPE"),
            (self._valid_payload(card_id=""), "EMPTY_FIELD"),
            (self._valid_payload(card_id=" PLT-797 "), "UNTRIMMED_WHITESPACE"),
            (self._valid_payload(card_id="PLT-797\nINJECT"), "CONTROL_CHARACTER_FORBIDDEN"),
            (
                self._valid_payload(card_id="A" * (MAX_IDENTIFIER_LENGTH + 1)),
                "FIELD_TOO_LONG",
            ),
            (
                self._valid_payload(requirement_id="REQ bad;drop"),
                "INVALID_IDENTIFIER_FORMAT",
            ),
            (
                self._valid_payload(indicator="i" * (MAX_INDICATOR_LENGTH + 1)),
                "FIELD_TOO_LONG",
            ),
            (self._valid_payload(indicator="bad\rindicator"), "CONTROL_CHARACTER_FORBIDDEN"),
            (
                self._valid_payload(idempotency_key="bad key with space"),
                "INVALID_IDEMPOTENCY_KEY",
            ),
            (
                self._valid_payload(idempotency_key="k" * (MAX_IDEMPOTENCY_KEY_LENGTH + 1)),
                "FIELD_TOO_LONG",
            ),
            (
                self._valid_payload(source="slo/" + "a" * MAX_PATH_LENGTH + ".yaml"),
                "FIELD_TOO_LONG",
            ),
            (self._valid_payload(source="../outside.yaml"), "INVALID_PATH"),
            (self._valid_payload(runbook_ref=123), "INVALID_FIELD_TYPE"),
            (self._valid_payload(runbook_ref=""), "EMPTY_FIELD"),
            (self._valid_payload(runbook_ref="../escape.md"), "INVALID_PATH"),
            (self._valid_payload(actor_role="user@example.invalid"), "ANONYMITY_VIOLATION"),
            (self._valid_payload(actor_role=""), "EMPTY_FIELD"),
        ]
        for bad_payload, expected_code in bad_payloads:
            with self.subTest(expected_code=expected_code, bad_payload=bad_payload):
                with self.assertRaises(TraceabilityInputError) as exc_ctx:
                    parse_traceability_request(bad_payload)
                codes = {i.code for i in exc_ctx.exception.report.issues}
                self.assertIn(expected_code, codes)

    def test_direct_malformed_request_and_service_guards_fail_closed(self) -> None:
        from observability_traceability.domain import (
            MAX_IDEMPOTENCY_KEY_LENGTH,
            MAX_IDENTIFIER_LENGTH,
            MAX_PATH_LENGTH,
            TraceabilityRequest,
            TraceabilityValidationError,
            validate_traceability_request_input,
        )

        service, store = self._make_service()
        malformed_direct = TraceabilityRequest(
            card_id="PLT-797\nINJECT",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            requirement_id="A" * (MAX_IDENTIFIER_LENGTH + 5),
            choreography_ref="docs/README.md",
            source="slo/" + "x" * MAX_PATH_LENGTH + ".yaml",
            indicator="requests-availability",
            runbook_ref="docs/runbooks/" + "y" * MAX_PATH_LENGTH + ".md",
            actor_role="owner",
            idempotency_key="k" * (MAX_IDEMPOTENCY_KEY_LENGTH + 5),
        )
        input_report = validate_traceability_request_input(malformed_direct)
        self.assertFalse(input_report.valid)
        input_codes = {i.code for i in input_report.issues}
        self.assertIn("CONTROL_CHARACTER_FORBIDDEN", input_codes)
        self.assertIn("FIELD_TOO_LONG", input_codes)

        with self.assertRaises(TraceabilityValidationError) as exc_ctx:
            service.process_request(malformed_direct)
        codes = {i.code for i in exc_ctx.exception.report.issues}
        self.assertIn("CONTROL_CHARACTER_FORBIDDEN", codes)
        self.assertIn("FIELD_TOO_LONG", codes)
        self.assertEqual(len(store.list_traces()), 0)
        self.assertEqual(len(store.list_audit_entries()), 0)

        # Non-string fields passed directly fail closed without AttributeError
        non_str_direct = TraceabilityRequest(
            card_id=123,  # type: ignore[arg-type]
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            requirement_id="REQ-1",
            choreography_ref="docs/README.md",
            source="slo/svc-acc-accounts-ledger.yaml",
            indicator="requests-availability",
            runbook_ref=999,  # type: ignore[arg-type]
            actor_role="owner",
            idempotency_key="obs-nonstr-001",
        )
        with self.assertRaises(TraceabilityValidationError) as exc_ctx2:
            service.process_request(non_str_direct)
        self.assertIn("INVALID_FIELD_TYPE", {i.code for i in exc_ctx2.exception.report.issues})
        self.assertEqual(len(store.list_traces()), 0)

    def test_service_raw_payload_validation_and_atomic_processing(self) -> None:
        from observability_traceability.domain import TraceabilityInputError

        service, store = self._make_service()
        valid_payload = self._valid_payload()

        # FP2 raw validation performs zero state writes
        report = service.validate_raw_request_payload(valid_payload)
        self.assertTrue(report.complete)
        self.assertEqual(len(store.list_traces()), 0)
        self.assertEqual(len(store.list_audit_entries()), 0)

        # Schema-valid payload with missing runbook returns incomplete report (0 W)
        gap_report = service.validate_raw_request_payload(
            self._valid_payload(runbook_ref="docs/runbooks/DoesNotExist.md")
        )
        self.assertFalse(gap_report.complete)
        self.assertIn("RUNBOOK_NOT_FOUND", {i.code for i in gap_report.issues})
        self.assertEqual(len(store.list_traces()), 0)

        # FP1 raw processing commits atomically and replays idempotently
        out1 = service.process_raw_request_payload(valid_payload)
        out2 = service.process_raw_request_payload(valid_payload)
        self.assertFalse(out1.replayed)
        self.assertTrue(out2.replayed)
        self.assertEqual(len(store.list_traces()), 1)
        self.assertEqual(len(store.list_audit_entries()), 1)
        head_before = store.head_hash()

        # Malformed payload fails closed with zero state corruption
        with self.assertRaises(TraceabilityInputError):
            service.process_raw_request_payload(
                self._valid_payload(extra_key="bad", idempotency_key="obs-val-002")
            )
        self.assertEqual(len(store.list_traces()), 1)
        self.assertEqual(len(store.list_audit_entries()), 1)
        self.assertEqual(store.head_hash(), head_before)

    def test_twelve_factor_config_validation_and_cli_validate_request(self) -> None:
        from observability_traceability.config import TraceabilityConfig
        from observability_traceability.domain import TraceabilityInputError
        from scripts.validate import observability_traceability_check as cli

        cfg = TraceabilityConfig.from_env(
            {"FBX_REPO_ROOT": str(ROOT), "FBX_STRICT_ANONYMITY": "false"}
        )
        self.assertFalse(cfg.strict_anonymity)

        with self.assertRaises(TraceabilityInputError):
            TraceabilityConfig.from_env({"FBX_STRICT_ANONYMITY": "maybe"})

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = pathlib.Path(tmpdir)
            valid_file = tmp / "valid-traceability.json"
            valid_file.write_text(json.dumps(self._valid_payload()), encoding="utf-8")

            out_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {"FBX_REPO_ROOT": str(ROOT), "FBX_AUDIT_STORE_PATH": ""},
                clear=False,
            ), redirect_stdout(out_buf):
                rc_ok = cli.main(["--validate-request", str(valid_file)])
            self.assertEqual(rc_ok, 0)
            self.assertIn("input-validation: OK", out_buf.getvalue())

            # Subprocess execution of --validate-request
            cli_path = ROOT / "scripts" / "validate" / "observability_traceability_check.py"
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
                json.dumps(self._valid_payload(unknown="x", card_id="PLT-797\nBAD")),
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
                json.dumps(self._valid_payload(runbook_ref="docs/runbooks/Missing.md")),
                encoding="utf-8",
            )
            err_gap = io.StringIO()
            with mock.patch.dict(
                os.environ, {"FBX_REPO_ROOT": str(ROOT)}, clear=False
            ), mock.patch("sys.stderr", err_gap):
                rc_gap = cli.main(["--validate-request", str(bad_gap_file)])
            self.assertEqual(rc_gap, 1)
            self.assertIn("RUNBOOK_NOT_FOUND", err_gap.getvalue())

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
                os.environ, {"FBX_STRICT_ANONYMITY": "invalid-bool"}, clear=False
            ), mock.patch("sys.stderr", err_cfg):
                rc_cfg = cli.main([])
            self.assertEqual(rc_cfg, 1)
            self.assertIn("traceability-config: FAIL", err_cfg.getvalue())


if __name__ == "__main__":
    unittest.main()
