"""Gherkin acceptance and unit tests for PLT-804 observability traceability concurrency."""
from __future__ import annotations

import io
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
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
    / "plt_ba_observability_traceability_followup_12.feature"
)


class TestPlt804GherkinAcceptance(unittest.TestCase):
    """Execute PLT-804 Gherkin specification scenarios end-to-end."""

    def test_gherkin_feature_tags_and_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in (
            "@PLT-804",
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


class TestPlt804TraceabilityConcurrency(unittest.TestCase):
    """Unit and integration tests for optimistic CAS versioning, thread safety, and concurrent JSONL."""

    def _make_service(self, repo_root: pathlib.Path | None = None, store=None):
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
            ),
            audit_store,
        )

    def _valid_request(self, **overrides):
        from observability_traceability.domain import TraceabilityRequest

        payload = {
            "card_id": "PLT-804",
            "use_case_id": "UC-BA-01",
            "feature_set_id": "BA-FS-01",
            "feature_id": "BA-F01",
            "requirement_id": "REQ-OBS-SLO-LEDGER-AVAIL",
            "choreography_ref": "docs/README.md",
            "source": "slo/svc-acc-accounts-ledger.yaml",
            "indicator": "requests-availability",
            "runbook_ref": "docs/runbooks/SLOAvailabilityBudgetBurn.md",
            "actor_role": "owner",
            "idempotency_key": "obs-conc-001",
            "expected_version": 0,
        }
        payload.update(overrides)
        return TraceabilityRequest(**payload)

    def test_optimistic_version_cas_and_invalid_expected_version_fail_closed(self) -> None:
        from observability_traceability.domain import (
            TraceabilityConcurrencyError,
            TraceabilityValidationError,
        )

        service, store = self._make_service()
        out1 = service.process_request(self._valid_request())
        self.assertEqual(out1.trace.version, 1)
        self.assertEqual(store.current_version("REQ-OBS-SLO-LEDGER-AVAIL"), 1)
        self.assertEqual(store.get_latest_trace("REQ-OBS-SLO-LEDGER-AVAIL"), out1.trace)

        # Stale expected_version=0 rejected fail-closed with zero state mutation
        with self.assertRaises(TraceabilityConcurrencyError) as conflict_ctx:
            service.process_request(
                self._valid_request(
                    indicator="requests-latency",
                    runbook_ref="docs/runbooks/SLOLatencyBudgetBurn.md",
                    idempotency_key="obs-stale-001",
                    expected_version=0,
                )
            )
        self.assertEqual(conflict_ctx.exception.requirement_id, "REQ-OBS-SLO-LEDGER-AVAIL")
        self.assertEqual(conflict_ctx.exception.expected_version, 0)
        self.assertEqual(conflict_ctx.exception.actual_version, 1)
        self.assertEqual(len(store.list_traces()), 1)

        # Negative or boolean expected_version fails closed as validation issue
        for bad_ver in (-1, True):
            with self.subTest(bad_ver=bad_ver):
                with self.assertRaises(TraceabilityValidationError) as val_ctx:
                    service.process_request(
                        self._valid_request(
                            idempotency_key=f"obs-bad-ver-{bad_ver}",
                            expected_version=bad_ver,  # type: ignore[arg-type]
                        )
                    )
                self.assertIn(
                    "INVALID_EXPECTED_VERSION",
                    {i.code for i in val_ctx.exception.report.issues},
                )

        # Matching expected_version=1 advances version to 2
        out2 = service.process_request(
            self._valid_request(
                indicator="requests-latency",
                runbook_ref="docs/runbooks/SLOLatencyBudgetBurn.md",
                idempotency_key="obs-v2-001",
                expected_version=1,
            )
        )
        self.assertEqual(out2.trace.version, 2)
        self.assertEqual(store.current_version("REQ-OBS-SLO-LEDGER-AVAIL"), 2)
        self.assertTrue(service.verify_audit_chain().valid)

    def test_multithreaded_contention_single_winner_and_concurrent_batch(self) -> None:
        from observability_traceability.domain import TraceabilityConcurrencyError

        service, store = self._make_service()
        workers = 8
        barrier = threading.Barrier(workers)

        def _contend(idx: int) -> str:
            barrier.wait()
            req = self._valid_request(
                indicator="requests-availability" if idx % 2 == 0 else "requests-latency",
                runbook_ref=(
                    "docs/runbooks/SLOAvailabilityBudgetBurn.md"
                    if idx % 2 == 0
                    else "docs/runbooks/SLOLatencyBudgetBurn.md"
                ),
                idempotency_key=f"race-{idx}",
                expected_version=0,
            )
            try:
                service.process_request(req)
                return "won"
            except TraceabilityConcurrencyError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_contend, range(workers)))

        self.assertEqual(results.count("won"), 1)
        self.assertEqual(results.count("conflict"), workers - 1)
        self.assertEqual(store.current_version("REQ-OBS-SLO-LEDGER-AVAIL"), 1)
        self.assertEqual(len(store.list_audit_entries()), 1)

        # Concurrent batch across distinct requirements serializes with intact hash chain
        batch = [
            self._valid_request(
                requirement_id="REQ-OBS-HEALTH-DOWN",
                source="prometheus/rules/service-health.rules.yml",
                indicator="ServiceAllInstancesDown",
                runbook_ref="docs/runbooks/ServiceAllInstancesDown.md",
                idempotency_key="batch-1",
                expected_version=0,
            ),
            self._valid_request(
                requirement_id="REQ-OBS-SCRAPE-FAIL",
                source="prometheus/rules/service-health.rules.yml",
                indicator="ServiceInstanceScrapeFailing",
                runbook_ref="docs/runbooks/ServiceInstanceScrapeFailing.md",
                idempotency_key="batch-2",
                expected_version=0,
            ),
            self._valid_request(
                requirement_id="REQ-OBS-DASH-RED",
                source="deploy/kustomize/base/grafana-dashboards/service-red.json",
                indicator="fbx-service-red",
                runbook_ref=None,
                idempotency_key="batch-3",
                expected_version=0,
            ),
            self._valid_request(
                requirement_id="REQ-OBS-SLO-LEDGER-AVAIL",
                indicator="requests-latency",
                runbook_ref="docs/runbooks/SLOLatencyBudgetBurn.md",
                idempotency_key="batch-4-v2",
                expected_version=1,
            ),
        ]
        outcomes = service.process_requests_concurrent(batch, max_workers=4)
        self.assertEqual(len(outcomes), 4)
        self.assertEqual(store.current_version("REQ-OBS-SLO-LEDGER-AVAIL"), 2)
        verification = service.verify_audit_chain()
        self.assertTrue(verification.valid)
        self.assertEqual(verification.entry_count, 5)

        with self.assertRaises(ValueError):
            service.process_requests_concurrent(batch, max_workers=0)

    def test_jsonl_concurrent_persistence_reload_and_cas_guards(self) -> None:
        from observability_traceability.adapters import JsonlAuditStore
        from observability_traceability.domain import TraceabilityConcurrencyError

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "traceability" / "concurrent.jsonl"
            store = JsonlAuditStore(store_path)
            service, _ = self._make_service(store=store)

            batch = [
                self._valid_request(
                    requirement_id="REQ-OBS-SLO-LEDGER-AVAIL",
                    idempotency_key="jc-1",
                    expected_version=0,
                ),
                self._valid_request(
                    requirement_id="REQ-OBS-HEALTH-DOWN",
                    source="prometheus/rules/service-health.rules.yml",
                    indicator="ServiceAllInstancesDown",
                    runbook_ref="docs/runbooks/ServiceAllInstancesDown.md",
                    idempotency_key="jc-2",
                    expected_version=0,
                ),
            ]
            outcomes = service.process_requests_concurrent(batch, max_workers=2)
            self.assertEqual(len(outcomes), 2)
            self.assertTrue(store_path.is_file())

            # Reload preserves versions and enforces CAS on reloaded store
            reloaded_store = JsonlAuditStore(store_path)
            reloaded_service, _ = self._make_service(store=reloaded_store)
            self.assertEqual(reloaded_store.current_version("REQ-OBS-SLO-LEDGER-AVAIL"), 1)
            with self.assertRaises(TraceabilityConcurrencyError):
                reloaded_store.commit_atomic_cas(
                    "stale-cas", "digest", 0, outcomes[0].trace, outcomes[0].audit_entry
                )
            self.assertTrue(reloaded_service.verify_audit_chain().valid)

    def test_concurrent_repository_audit_config_and_cli_workers(self) -> None:
        from observability_traceability.config import TraceabilityConfig
        from scripts.validate import observability_traceability_check as cli

        cfg = TraceabilityConfig.from_env({"FBX_MAX_CONCURRENCY_WORKERS": "6"})
        self.assertEqual(cfg.max_concurrency_workers, 6)
        for bad_env in (
            {"FBX_MAX_CONCURRENCY_WORKERS": "0"},
            {"FBX_MAX_CONCURRENCY_WORKERS": "abc"},
        ):
            with self.subTest(bad_env=bad_env):
                with self.assertRaises(ValueError):
                    TraceabilityConfig.from_env(bad_env)

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "cli-conc.jsonl"
            out_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(ROOT),
                    "FBX_CHOREOGRAPHY_REF": "docs/README.md",
                    "FBX_AUDIT_STORE_PATH": str(store_path),
                    "FBX_MAX_CONCURRENCY_WORKERS": "4",
                },
                clear=False,
            ), redirect_stdout(out_buf):
                rc = cli.main(["--json-log", "--workers", "4"])
            self.assertEqual(rc, 0)
            self.assertTrue(store_path.is_file())
            self.assertIn("traceability-audit: OK", out_buf.getvalue())

            err_buf = io.StringIO()
            with mock.patch.dict(
                os.environ, {"FBX_MAX_CONCURRENCY_WORKERS": "0"}, clear=False
            ), mock.patch("sys.stderr", err_buf):
                rc_bad = cli.main([])
            self.assertEqual(rc_bad, 1)
            self.assertIn("traceability-config: FAIL", err_buf.getvalue())

        cli_path = ROOT / "scripts" / "validate" / "observability_traceability_check.py"
        proc = subprocess.run(
            [sys.executable, str(cli_path), "--workers", "4"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("traceability-audit: OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
