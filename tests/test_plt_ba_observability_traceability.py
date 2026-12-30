"""Acceptance (Gherkin) and unit tests for PLT-780 observability traceability & audit trail."""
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
    / "plt_ba_observability_traceability_followup_6.feature"
)


class TestPlt780GherkinAcceptance(unittest.TestCase):
    """Execute the PLT-780 Gherkin feature specification end-to-end."""

    def test_gherkin_feature_tags_and_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing Gherkin feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in ("@PLT-780", "@UC-BA-01", "@BA-FS-01", "@BA-F01", "@ba-mvp", "@p0", "@happy", "@negative"):
            self.assertIn(tag, text)
        executed = gherkin_steps.run_feature_file(FEATURE_FILE)
        self.assertEqual(len(executed), 2)
        self.assertEqual(len(executed[0][1]), 3)
        self.assertEqual(len(executed[1][1]), 3)


class TestPlt780TraceabilityDomainAndService(unittest.TestCase):
    """Unit and integration tests for domain invariants, FP1/FP2, storage, config, and CLI."""

    def _make_service(self, repo_root: pathlib.Path | None = None, store=None):
        from observability_traceability.adapters import (
            InMemoryAuditStore,
            RepoEvidenceAdapter,
            SystemClock,
        )
        from observability_traceability.service import ObservabilityTraceabilityService

        audit_store = store if store is not None else InMemoryAuditStore()
        evidence_repo = RepoEvidenceAdapter(repo_root or ROOT)
        return (
            ObservabilityTraceabilityService(
                evidence_repo=evidence_repo,
                audit_store=audit_store,
                clock=SystemClock(),
            ),
            audit_store,
        )

    def _valid_request(self, **overrides):
        from observability_traceability.domain import TraceabilityRequest

        payload = {
            "card_id": "PLT-780",
            "use_case_id": "UC-BA-01",
            "feature_set_id": "BA-FS-01",
            "feature_id": "BA-F01",
            "requirement_id": "REQ-OBS-SLO-LEDGER-AVAIL",
            "choreography_ref": "docs/README.md",
            "source": "slo/svc-acc-accounts-ledger.yaml",
            "indicator": "requests-availability",
            "runbook_ref": "docs/runbooks/SLOAvailabilityBudgetBurn.md",
            "actor_role": "owner",
            "idempotency_key": "req-001",
        }
        payload.update(overrides)
        return TraceabilityRequest(**payload)

    def test_fp1_records_slo_alert_dashboard_and_loki_traceability_with_hash_chain(self) -> None:
        service, store = self._make_service()

        req_slo = self._valid_request()
        req_alert = self._valid_request(
            requirement_id="REQ-OBS-ALERT-HEALTH",
            source="prometheus/rules/service-health.rules.yml",
            indicator="ServiceAllInstancesDown",
            runbook_ref="docs/runbooks/ServiceAllInstancesDown.md",
            idempotency_key="req-002",
        )
        req_dash = self._valid_request(
            requirement_id="REQ-OBS-DASH-RED",
            source="deploy/kustomize/base/grafana-dashboards/service-red.json",
            indicator="fbx-service-red",
            runbook_ref=None,
            idempotency_key="req-003",
        )
        req_loki = self._valid_request(
            requirement_id="REQ-OBS-LOKI-KC",
            source="deploy/kustomize/base/loki-rules/identity-admin-events.yaml",
            indicator="KeycloakServiceAccountAdminEventOutOfScope",
            runbook_ref="docs/runbooks/KeycloakServiceAccountAdminEventOutOfScope.md",
            idempotency_key="req-004",
        )

        out1 = service.process_request(req_slo)
        out2 = service.process_request(req_alert)
        out3 = service.process_request(req_dash)
        out4 = service.process_request(req_loki)

        self.assertFalse(out1.replayed)
        self.assertEqual(out1.audit_entry.sequence, 1)
        self.assertEqual(out2.audit_entry.sequence, 2)
        self.assertEqual(out2.audit_entry.previous_hash, out1.audit_entry.entry_hash)
        self.assertEqual(out3.audit_entry.previous_hash, out2.audit_entry.entry_hash)
        self.assertEqual(out4.audit_entry.previous_hash, out3.audit_entry.entry_hash)
        self.assertEqual(len(store.list_traces()), 4)

        verification = service.verify_audit_chain()
        self.assertTrue(verification.valid)
        self.assertEqual(verification.entry_count, 4)
        self.assertEqual(verification.head_hash, out4.audit_entry.entry_hash)
        self.assertEqual(verification.errors, ())

    def test_idempotency_replay_returns_same_outcome_and_conflicting_payload_fails_closed(self) -> None:
        from observability_traceability.domain import TraceabilityConflictError

        service, store = self._make_service()
        req = self._valid_request()

        first = service.process_request(req)
        replay = service.process_request(req)

        self.assertFalse(first.replayed)
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.audit_entry.entry_hash, first.audit_entry.entry_hash)
        self.assertEqual(len(store.list_audit_entries()), 1)

        conflicting = self._valid_request(indicator="requests-latency")
        with self.assertRaises(TraceabilityConflictError):
            service.process_request(conflicting)

        self.assertEqual(len(store.list_audit_entries()), 1)
        self.assertEqual(len(store.list_traces()), 1)

    def test_fp2_fails_closed_on_missing_source_or_indicator_or_bad_paths(self) -> None:
        from observability_traceability.domain import TraceabilityValidationError

        service, store = self._make_service()
        service.process_request(self._valid_request())

        bad_cases = [
            (
                self._valid_request(
                    requirement_id="REQ-BAD-1",
                    source="",
                    idempotency_key="bad-1",
                ),
                "MISSING_SOURCE",
            ),
            (
                self._valid_request(
                    requirement_id="REQ-BAD-2",
                    indicator="   ",
                    idempotency_key="bad-2",
                ),
                "MISSING_INDICATOR",
            ),
            (
                self._valid_request(
                    requirement_id="REQ-BAD-3",
                    source="slo/does-not-exist.yaml",
                    idempotency_key="bad-3",
                ),
                "SOURCE_NOT_FOUND",
            ),
            (
                self._valid_request(
                    requirement_id="REQ-BAD-4",
                    source="../outside.yaml",
                    idempotency_key="bad-4",
                ),
                "INVALID_PATH",
            ),
            (
                self._valid_request(
                    requirement_id="REQ-BAD-5",
                    choreography_ref="docs/NON_EXISTENT.md",
                    idempotency_key="bad-5",
                ),
                "CHOREOGRAPHY_REF_NOT_FOUND",
            ),
            (
                self._valid_request(
                    requirement_id="REQ-BAD-6",
                    indicator="non-existent-indicator-xyz",
                    idempotency_key="bad-6",
                ),
                "INDICATOR_NOT_FOUND_IN_SOURCE",
            ),
            (
                self._valid_request(
                    requirement_id="REQ-BAD-7",
                    runbook_ref="docs/runbooks/NonExistentRunbook.md",
                    idempotency_key="bad-7",
                ),
                "RUNBOOK_NOT_FOUND",
            ),
            (
                self._valid_request(
                    requirement_id="REQ-BAD-8",
                    actor_role="person@example.invalid",
                    idempotency_key="bad-8",
                ),
                "ANONYMITY_VIOLATION",
            ),
            (
                self._valid_request(
                    requirement_id="REQ-BAD-9",
                    card_id="",
                    use_case_id="",
                    feature_set_id="",
                    feature_id="",
                    choreography_ref="",
                    idempotency_key="",
                ),
                "MISSING_CHOREOGRAPHY_REF",
            ),
        ]

        for bad_req, expected_code in bad_cases:
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(TraceabilityValidationError) as ctx:
                    service.process_request(bad_req)
                codes = {issue.code for issue in ctx.exception.report.issues}
                self.assertIn(expected_code, codes)
                self.assertFalse(ctx.exception.report.complete)
                self.assertEqual(len(store.list_traces()), 1)
                self.assertEqual(len(store.list_audit_entries()), 1)

    def test_state_transition_guard_rejects_invalid_transitions(self) -> None:
        from observability_traceability.domain import (
            InvalidStateTransitionError,
            TraceabilityState,
            assert_valid_transition,
        )

        assert_valid_transition(TraceabilityState.DRAFT, TraceabilityState.VALIDATED)
        assert_valid_transition(TraceabilityState.VALIDATED, TraceabilityState.RECORDED)
        assert_valid_transition(TraceabilityState.DRAFT, TraceabilityState.REJECTED)

        with self.assertRaises(InvalidStateTransitionError):
            assert_valid_transition(TraceabilityState.DRAFT, TraceabilityState.RECORDED)
        with self.assertRaises(InvalidStateTransitionError):
            assert_valid_transition(TraceabilityState.RECORDED, TraceabilityState.DRAFT)

    def test_jsonl_audit_store_persistence_atomicity_and_tamper_detection(self) -> None:
        from observability_traceability.adapters import JsonlAuditStore

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "audit" / "traceability.jsonl"
            store = JsonlAuditStore(store_path)
            service, _ = self._make_service(store=store)

            out1 = service.process_request(self._valid_request())
            out2 = service.process_request(
                self._valid_request(
                    requirement_id="REQ-OBS-ALERT-2",
                    source="prometheus/rules/service-health.rules.yml",
                    indicator="ServiceInstanceScrapeFailing",
                    runbook_ref="docs/runbooks/ServiceInstanceScrapeFailing.md",
                    idempotency_key="plt-780-alert-2",
                )
            )
            self.assertTrue(store_path.is_file())

            reloaded_store = JsonlAuditStore(store_path)
            reloaded_service, _ = self._make_service(store=reloaded_store)
            self.assertEqual(len(reloaded_store.list_traces()), 2)
            self.assertEqual(len(reloaded_store.list_audit_entries()), 2)
            self.assertEqual(
                reloaded_store.list_audit_entries()[-1].entry_hash,
                out2.audit_entry.entry_hash,
            )
            self.assertTrue(reloaded_service.verify_audit_chain().valid)

            # Simulate tampering in persisted audit file and ensure chain verification catches it.
            lines = store_path.read_text(encoding="utf-8").splitlines()
            tampered_record = json.loads(lines[0])
            tampered_record["entry"]["indicator"] = "tampered-indicator"
            lines[0] = json.dumps(tampered_record, sort_keys=True)
            store_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            tampered_store = JsonlAuditStore(store_path)
            tampered_service, _ = self._make_service(store=tampered_store)
            verification = tampered_service.verify_audit_chain()
            self.assertFalse(verification.valid)
            self.assertTrue(len(verification.errors) >= 1)
            self.assertEqual(out1.audit_entry.sequence, 1)

    def test_audit_repository_covers_all_slos_rules_and_dashboards(self) -> None:
        service, store = self._make_service()
        summary = service.audit_repository(
            card_id="PLT-780",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            choreography_ref="docs/README.md",
            actor_role="owner",
        )
        self.assertTrue(summary.complete, f"Incomplete repository requirements: {summary.incomplete_reports}")
        self.assertGreaterEqual(summary.recorded_count, 50)
        self.assertEqual(len(summary.incomplete_reports), 0)
        self.assertTrue(summary.chain_verification.valid)
        self.assertEqual(summary.chain_verification.entry_count, summary.recorded_count)
        self.assertEqual(len(store.list_audit_entries()), summary.recorded_count)

    def test_audit_repository_reports_incomplete_artifacts_in_synthetic_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            (repo / "docs" / "runbooks").mkdir(parents=True)
            (repo / "slo").mkdir(parents=True)
            (repo / "prometheus" / "rules").mkdir(parents=True)
            (repo / "deploy" / "kustomize" / "base" / "grafana-dashboards").mkdir(parents=True)
            (repo / "deploy" / "kustomize" / "base" / "loki-rules").mkdir(parents=True)

            (repo / "docs" / "README.md").write_text("# Docs\n", encoding="utf-8")
            # SLO missing indicator name/query
            (repo / "slo" / "svc-broken.yaml").write_text(
                "version: prometheus/v1\nservice: svc-broken\nslos:\n  - name: ''\n",
                encoding="utf-8",
            )
            # Prometheus alert missing runbook file
            (repo / "prometheus" / "rules" / "broken.rules.yml").write_text(
                "groups:\n"
                "  - name: test-group\n"
                "    rules:\n"
                "      - alert: BrokenAlert\n"
                "        expr: up == 0\n"
                "        annotations:\n"
                "          runbook_url: https://example.invalid/docs/runbooks/BrokenAlert.md\n",
                encoding="utf-8",
            )
            # Dashboard missing uid
            (repo / "deploy" / "kustomize" / "base" / "grafana-dashboards" / "broken.json").write_text(
                json.dumps({"title": "No UID Dashboard", "panels": []}),
                encoding="utf-8",
            )

            service, _ = self._make_service(repo_root=repo)
            summary = service.audit_repository(
                card_id="PLT-780",
                use_case_id="UC-BA-01",
                feature_set_id="BA-FS-01",
                feature_id="BA-F01",
                choreography_ref="docs/README.md",
                actor_role="owner",
            )
            self.assertFalse(summary.complete)
            self.assertGreaterEqual(len(summary.incomplete_reports), 3)

    def test_twelve_factor_config_and_structured_stdout_logging(self) -> None:
        from observability_traceability.config import TraceabilityConfig, emit_audit_log

        with mock.patch.dict(
            os.environ,
            {
                "FBX_REPO_ROOT": str(ROOT),
                "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                "FBX_ACTOR_ROLE": "sre-operator",
                "FBX_STRICT_ANONYMITY": "true",
                "FBX_CARD_ID": "PLT-780",
            },
            clear=False,
        ):
            cfg = TraceabilityConfig.from_env()
            self.assertEqual(cfg.repo_root, ROOT.resolve())
            self.assertEqual(cfg.choreography_ref, "docs/README.md")
            self.assertEqual(cfg.actor_role, "sre-operator")
            self.assertTrue(cfg.strict_anonymity)
            self.assertEqual(cfg.card_id, "PLT-780")

        buf = io.StringIO()
        with redirect_stdout(buf):
            emit_audit_log(
                event="traceability.recorded",
                card_id="PLT-780",
                requirement_id="REQ-1",
                outcome="RECORDED",
                entry_hash="abc123",
            )
        parsed = json.loads(buf.getvalue().strip())
        self.assertEqual(parsed["event"], "traceability.recorded")
        self.assertEqual(parsed["card_id"], "PLT-780")
        self.assertEqual(parsed["outcome"], "RECORDED")

    def test_cli_validator_succeeds_on_repo_and_fails_closed_on_missing_choreography(self) -> None:
        cli = ROOT / "scripts" / "validate" / "observability_traceability_check.py"
        self.assertTrue(cli.is_file(), f"Missing CLI script: {cli}")

        ok_proc = subprocess.run(
            [sys.executable, str(cli)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok_proc.returncode, 0, msg=ok_proc.stderr + ok_proc.stdout)
        self.assertIn("traceability-audit: OK", ok_proc.stdout)

        bad_env = dict(os.environ)
        bad_env["FBX_CHOREOGRAPHY_REF"] = "docs/MISSING_CHOREOGRAPHY.md"
        fail_proc = subprocess.run(
            [sys.executable, str(cli)],
            cwd=str(ROOT),
            env=bad_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(fail_proc.returncode, 0)
        self.assertIn("FAIL", fail_proc.stderr + fail_proc.stdout)

    def test_cli_in_process_branches_and_jsonl_output(self) -> None:
        from scripts.validate import observability_traceability_check as cli

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "cli-audit.jsonl"
            out_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(ROOT),
                    "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                    "FBX_AUDIT_STORE_PATH": str(store_path),
                    "FBX_ACTOR_ROLE": "owner",
                },
                clear=False,
            ), redirect_stdout(out_buf):
                rc = cli.main(["--json-log"])
            self.assertEqual(rc, 0)
            self.assertTrue(store_path.is_file())
            self.assertIn("traceability-audit: OK", out_buf.getvalue())

            empty_repo = pathlib.Path(tmpdir) / "empty-repo"
            empty_repo.mkdir()
            err_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(empty_repo),
                    "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                    "FBX_AUDIT_STORE_PATH": "",
                },
                clear=False,
            ), mock.patch("sys.stderr", err_buf):
                rc_empty = cli.main([])
            self.assertEqual(rc_empty, 1)
            self.assertIn("no observability requirements discovered", err_buf.getvalue())

            broken_repo = pathlib.Path(tmpdir) / "broken-repo"
            (broken_repo / "slo").mkdir(parents=True)
            (broken_repo / "slo" / "svc-empty.yaml").write_text("version: prometheus/v1\n", encoding="utf-8")
            err_buf2 = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(broken_repo),
                    "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                    "FBX_AUDIT_STORE_PATH": "",
                },
                clear=False,
            ), mock.patch("sys.stderr", err_buf2):
                rc_broken = cli.main([])
            self.assertEqual(rc_broken, 1)
            self.assertIn("traceability-audit: FAIL", err_buf2.getvalue())

    def test_domain_and_adapter_edge_cases_and_chain_integrity(self) -> None:
        from observability_traceability.adapters import (
            InMemoryAuditStore,
            JsonlAuditStore,
            RepoEvidenceAdapter,
        )
        from observability_traceability.config import TraceabilityConfig, emit_audit_log
        from observability_traceability.domain import (
            GENESIS_HASH,
            AuditEntry,
            TraceabilityState,
            TraceabilityValidationError,
            is_safe_repo_relative_path,
        )

        # Path hygiene edge cases
        self.assertFalse(is_safe_repo_relative_path(""))
        self.assertFalse(is_safe_repo_relative_path(" docs/README.md"))
        self.assertFalse(is_safe_repo_relative_path("docs\\README.md"))
        self.assertFalse(is_safe_repo_relative_path("/etc/hosts"))
        self.assertFalse(is_safe_repo_relative_path("~/file.yaml"))
        self.assertFalse(is_safe_repo_relative_path("C:file.yaml"))
        self.assertFalse(is_safe_repo_relative_path("docs/../secret.yaml"))
        self.assertTrue(is_safe_repo_relative_path("docs/README.md"))

        # Default bool parsing in config when env var unset
        cfg = TraceabilityConfig.from_env({"FBX_REPO_ROOT": str(ROOT)})
        self.assertTrue(cfg.strict_anonymity)
        log_buf = io.StringIO()
        with redirect_stdout(log_buf):
            emit_audit_log(
                event="traceability.check",
                card_id="PLT-780",
                requirement_id="REQ-1",
                outcome="OK",
                details={"count": 1},
            )
        self.assertIn('"count":1', log_buf.getvalue())

        # Evidence adapter indicator edge cases: dashboard panel title/expr, invalid JSON, markdown, missing
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            dash_dir = repo / "deploy" / "kustomize" / "base" / "grafana-dashboards"
            dash_dir.mkdir(parents=True)
            (dash_dir / "good.json").write_text(
                json.dumps(
                    {
                        "uid": "fbx-good",
                        "title": "Good Dashboard",
                        "panels": [
                            "not-a-dict",
                            {
                                "title": "Panel Latency",
                                "targets": [{"expr": "sum(rate(http_requests_total[5m]))"}],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (dash_dir / "bad.json").write_text("{not-json", encoding="utf-8")
            (dash_dir / "list.json").write_text("[]", encoding="utf-8")
            (repo / "docs").mkdir(parents=True)
            (repo / "docs" / "README.md").write_text("Indicator: custom-doc-marker\n", encoding="utf-8")
            loki_dir = repo / "deploy" / "kustomize" / "base" / "loki-rules"
            loki_dir.mkdir(parents=True)
            (loki_dir / "kustomization.yaml").write_text("resources: []\n", encoding="utf-8")

            adapter = RepoEvidenceAdapter(repo)
            self.assertFalse(adapter.indicator_exists("docs/README.md", ""))
            self.assertFalse(adapter.indicator_exists("docs/missing.md", "x"))
            self.assertTrue(adapter.indicator_exists("docs/README.md", "custom-doc-marker"))
            self.assertTrue(
                adapter.indicator_exists(
                    "deploy/kustomize/base/grafana-dashboards/good.json", "Panel Latency"
                )
            )
            self.assertTrue(
                adapter.indicator_exists(
                    "deploy/kustomize/base/grafana-dashboards/good.json", "http_requests_total"
                )
            )
            self.assertFalse(
                adapter.indicator_exists(
                    "deploy/kustomize/base/grafana-dashboards/good.json", "missing-metric"
                )
            )
            self.assertFalse(
                adapter.indicator_exists("deploy/kustomize/base/grafana-dashboards/bad.json", "x")
            )
            self.assertFalse(
                adapter.indicator_exists("deploy/kustomize/base/grafana-dashboards/list.json", "x")
            )
            self.assertIsNone(adapter._resolve_confined("../outside"))
            discovered = adapter.discover_requirements()
            self.assertTrue(any(d["source"].endswith("bad.json") and d["indicator"] == "" for d in discovered))

        # Validation report serialization and additional invalid path fields
        service, store = self._make_service()
        with self.assertRaises(TraceabilityValidationError) as exc_ctx:
            service.process_request(
                self._valid_request(
                    requirement_id="",
                    choreography_ref="../bad.md",
                    runbook_ref="../bad-rb.md",
                    idempotency_key="bad-paths-all",
                )
            )
        report_dict = exc_ctx.exception.report.to_dict()
        self.assertFalse(report_dict["complete"])
        self.assertIn("MISSING_REQUIREMENT_ID", {i["code"] for i in report_dict["issues"]})

        # Store concurrency/sequence guards + verify_audit_chain sequence/link mismatch
        outcome = service.process_request(self._valid_request())
        with self.assertRaises(RuntimeError):
            store.commit_atomic("dup-seq", "abc", outcome.trace, outcome.audit_entry)

        broken_entry = AuditEntry(
            sequence=99,
            previous_hash="f" * 64,
            timestamp_utc="2026-12-30T00:00:00Z",
            card_id="PLT-780",
            requirement_id="REQ-BROKEN",
            from_state=TraceabilityState.VALIDATED,
            to_state=TraceabilityState.RECORDED,
            choreography_ref="docs/README.md",
            source="slo/svc-acc-accounts-ledger.yaml",
            indicator="requests-availability",
            actor_role="owner",
            idempotency_key="broken-seq",
            entry_hash=GENESIS_HASH,
        )
        store._entries.append(broken_entry)
        verification = service.verify_audit_chain()
        self.assertFalse(verification.valid)
        self.assertTrue(any("sequence gap" in e for e in verification.errors))
        self.assertTrue(any("broken previous_hash" in e for e in verification.errors))

        # JsonlAuditStore sequence guard and atomic write rollback on os.replace failure
        with tempfile.TemporaryDirectory() as tmpdir:
            jpath = pathlib.Path(tmpdir) / "store.jsonl"
            jstore = JsonlAuditStore(jpath)
            with self.assertRaises(RuntimeError):
                jstore.commit_atomic("bad-seq", "abc", outcome.trace, broken_entry)
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    jstore.commit_atomic("k1", "d1", outcome.trace, outcome.audit_entry)
            self.assertEqual(len(jstore.list_audit_entries()), 0)
            self.assertFalse(jpath.exists())
            # Blank lines in jsonl file are ignored on reload
            jpath.write_text("\n", encoding="utf-8")
            reloaded_empty = JsonlAuditStore(jpath)
            self.assertEqual(len(reloaded_empty.list_audit_entries()), 0)

    def test_cli_reports_audit_chain_tampering_and_adapter_symlink_confinement(self) -> None:
        from observability_traceability.adapters import RepoEvidenceAdapter
        from scripts.validate import observability_traceability_check as cli

        with tempfile.TemporaryDirectory() as tmpdir:
            base = pathlib.Path(tmpdir)
            outside = base / "outside.md"
            outside.write_text("outside secret\n", encoding="utf-8")

            repo = base / "repo"
            (repo / "docs" / "runbooks").mkdir(parents=True)
            (repo / "slo").mkdir(parents=True)
            (repo / "docs" / "README.md").write_text("# Docs\n", encoding="utf-8")
            (repo / "docs" / "runbooks" / "SLOAvailabilityBudgetBurn.md").write_text(
                "# Runbook\n", encoding="utf-8"
            )
            (repo / "slo" / "svc-demo.yaml").write_text(
                "version: prometheus/v1\n"
                "service: svc-demo\n"
                "slos:\n"
                "  - name: requests-availability\n"
                "    sli:\n"
                "      events:\n"
                "        error_query: sum(rate(errors[5m]))\n"
                "        total_query: sum(rate(total[5m]))\n"
                "    alerting:\n"
                "      name: SLOAvailabilityBudgetBurn\n"
                "      annotations:\n"
                "        runbook_url: https://example.invalid/docs/runbooks/SLOAvailabilityBudgetBurn.md\n",
                encoding="utf-8",
            )
            escape_link = repo / "docs" / "escape.md"
            escape_link.symlink_to(outside)

            adapter = RepoEvidenceAdapter(repo)
            self.assertIsNone(adapter._resolve_confined("docs/escape.md"))
            self.assertFalse(adapter.artifact_exists("docs/escape.md"))
            self.assertTrue(
                adapter.indicator_exists("slo/svc-demo.yaml", "SLOAvailabilityBudgetBurn")
            )

            store_path = base / "audit.jsonl"
            out_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(repo),
                    "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                    "FBX_AUDIT_STORE_PATH": str(store_path),
                    "FBX_ACTOR_ROLE": "owner",
                },
                clear=False,
            ), redirect_stdout(out_buf):
                rc_ok = cli.main([])
            self.assertEqual(rc_ok, 0)
            self.assertIn("traceability-audit: OK", out_buf.getvalue())

            # Tamper with persisted JSONL entry and verify CLI reports audit chain failure.
            lines = store_path.read_text(encoding="utf-8").splitlines()
            tampered = json.loads(lines[0])
            tampered["entry"]["indicator"] = "tampered-cli-indicator"
            lines[0] = json.dumps(tampered, sort_keys=True)
            store_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            err_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(repo),
                    "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                    "FBX_AUDIT_STORE_PATH": str(store_path),
                    "FBX_ACTOR_ROLE": "owner",
                },
                clear=False,
            ), mock.patch("sys.stderr", err_buf):
                rc_tampered = cli.main([])
            self.assertEqual(rc_tampered, 1)
            self.assertIn("traceability-audit: FAIL audit chain:", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
