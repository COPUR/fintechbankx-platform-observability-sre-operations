"""Gherkin acceptance and unit tests for PLT-798 service SLO ownership & concurrency."""
from __future__ import annotations

import io
import json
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

from tests.steps import plt_ba_service_slo_ownership_steps as gherkin_steps

FEATURE_FILE = (
    ROOT
    / "tests"
    / "features"
    / "plt-ba"
    / "plt_ba_service_slo_ownership_followup_10.feature"
)


class TestPlt798GherkinAcceptance(unittest.TestCase):
    """Execute PLT-798 Gherkin specification scenarios end-to-end."""

    def test_gherkin_feature_tags_and_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in (
            "@PLT-798",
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


class TestPlt798ServiceSloOwnershipConcurrency(unittest.TestCase):
    """Unit and integration tests for FP1/FP2, optimistic locking, thread-safe stores, config, and CLI."""

    def _make_service(self, repo_root: pathlib.Path | None = None, store=None, strict_anonymity: bool = True):
        from service_slo_ownership.adapters import (
            RepoSloEvidenceAdapter,
            SystemClock,
            ThreadSafeInMemoryOwnershipStore,
        )
        from service_slo_ownership.service import ServiceSloOwnershipService

        ownership_store = store if store is not None else ThreadSafeInMemoryOwnershipStore()
        evidence = RepoSloEvidenceAdapter(repo_root or ROOT)
        return (
            ServiceSloOwnershipService(
                evidence_repo=evidence,
                ownership_store=ownership_store,
                clock=SystemClock(),
                strict_anonymity=strict_anonymity,
            ),
            ownership_store,
        )

    def _valid_request(self, **overrides):
        from service_slo_ownership.domain import SloOwnershipRequest

        payload = {
            "card_id": "PLT-798",
            "use_case_id": "UC-BA-01",
            "feature_set_id": "BA-FS-01",
            "feature_id": "BA-F01",
            "service_id": "svc-acc-accounts-ledger",
            "slo_name": "requests-availability",
            "objective_target": 99.9,
            "choreography_ref": "docs/README.md",
            "slo_spec_ref": "slo/svc-acc-accounts-ledger.yaml",
            "owner_role": "corebanking-squad",
            "recovery_runbook_ref": "docs/runbooks/SLOAvailabilityBudgetBurn.md",
            "actor_role": "owner",
            "idempotency_key": "slo-001",
            "expected_version": 0,
        }
        payload.update(overrides)
        return SloOwnershipRequest(**payload)

    def test_fp1_optimistic_concurrency_versioning_and_idempotency(self) -> None:
        from service_slo_ownership.domain import (
            ConcurrencyConflictError,
            IdempotencyConflictError,
        )

        service, store = self._make_service()
        req_v1 = self._valid_request()
        out1 = service.process_ownership(req_v1)
        replay1 = service.process_ownership(req_v1)

        self.assertFalse(out1.replayed)
        self.assertTrue(replay1.replayed)
        self.assertEqual(out1.record.version, 1)
        self.assertEqual(replay1.audit_entry.entry_hash, out1.audit_entry.entry_hash)
        self.assertEqual(store.current_version(req_v1.objective_key), 1)
        self.assertEqual(store.get_latest_record(req_v1.objective_key), out1.record)

        # Same idempotency key with conflicting payload fails closed
        with self.assertRaises(IdempotencyConflictError):
            service.process_ownership(self._valid_request(objective_target=99.95))

        # Stale expected_version (0 instead of 1) fails closed with ConcurrencyConflictError
        with self.assertRaises(ConcurrencyConflictError) as conflict_ctx:
            service.process_ownership(
                self._valid_request(
                    objective_target=99.95,
                    idempotency_key="slo-stale-001",
                    expected_version=0,
                )
            )
        self.assertEqual(conflict_ctx.exception.expected_version, 0)
        self.assertEqual(conflict_ctx.exception.actual_version, 1)
        self.assertEqual(len(store.list_records()), 1)

        # Correct expected_version=1 advances cleanly to version 2
        out2 = service.process_ownership(
            self._valid_request(
                objective_target=99.95,
                idempotency_key="slo-v2-001",
                expected_version=1,
            )
        )
        self.assertEqual(out2.record.version, 2)
        self.assertEqual(out2.audit_entry.sequence, 2)
        self.assertEqual(out2.audit_entry.previous_hash, out1.audit_entry.entry_hash)
        self.assertTrue(service.verify_audit_chain().valid)

    def test_multithreaded_contention_single_winner_and_intact_hash_chain(self) -> None:
        from service_slo_ownership.domain import ConcurrencyConflictError

        service, store = self._make_service()
        # 1) High-contention race on the same objective (expected_version=0): exactly 1 winner, N-1 conflicts
        worker_count = 8
        barrier = threading.Barrier(worker_count)

        def _contend(idx: int) -> str:
            barrier.wait()
            req = self._valid_request(
                objective_target=99.1 + idx * 0.05,
                idempotency_key=f"race-key-{idx}",
                expected_version=0,
            )
            try:
                service.process_ownership(req)
                return "won"
            except ConcurrencyConflictError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            outcomes = list(pool.map(_contend, range(worker_count)))

        self.assertEqual(outcomes.count("won"), 1)
        self.assertEqual(outcomes.count("conflict"), worker_count - 1)
        self.assertEqual(store.current_version("svc-acc-accounts-ledger:requests-availability"), 1)
        self.assertEqual(len(store.list_audit_entries()), 1)

        # 2) Concurrent batch across distinct SLO objectives serializes cleanly with zero lost writes
        distinct_specs = [
            ("svc-acc-accounts-ledger", "requests-latency", "slo/svc-acc-accounts-ledger.yaml", "corebanking-squad", "docs/runbooks/SLOLatencyBudgetBurn.md"),
            ("svc-cmp-evidence", "requests-availability", "slo/svc-cmp-evidence.yaml", "compliance-squad", "docs/runbooks/SLOAvailabilityBudgetBurn.md"),
            ("svc-cus-profile-kyc", "requests-availability", "slo/svc-cus-profile-kyc.yaml", "customer-squad", "docs/runbooks/SLOAvailabilityBudgetBurn.md"),
            ("svc-ln-loan-lifecycle", "requests-availability", "slo/svc-ln-loan-lifecycle.yaml", "lending-squad", "docs/runbooks/SLOAvailabilityBudgetBurn.md"),
            ("svc-pay-initiation-settlement", "requests-availability", "slo/svc-pay-initiation-settlement.yaml", "payments-squad", "docs/runbooks/SLOAvailabilityBudgetBurn.md"),
            ("svc-rsk-decisioning", "requests-availability", "slo/svc-rsk-decisioning.yaml", "risk-squad", "docs/runbooks/SLOAvailabilityBudgetBurn.md"),
        ]
        batch = [
            self._valid_request(
                service_id=svc,
                slo_name=slo,
                slo_spec_ref=spec,
                owner_role=owner,
                recovery_runbook_ref=rb,
                idempotency_key=f"batch-{idx}",
                expected_version=0,
            )
            for idx, (svc, slo, spec, owner, rb) in enumerate(distinct_specs)
        ]
        results = service.process_batch_concurrent(batch, max_workers=4)
        self.assertEqual(len(results), len(batch))
        verification = service.verify_audit_chain()
        self.assertTrue(verification.valid)
        self.assertEqual(verification.entry_count, 1 + len(batch))

        with self.assertRaises(ValueError):
            service.process_batch_concurrent(batch, max_workers=0)

    def test_fp2_missing_owner_runbook_and_policy_gaps_fail_closed(self) -> None:
        from service_slo_ownership.domain import SloArchitectureGapError

        service, store = self._make_service()
        service.process_ownership(self._valid_request())

        bad_cases = [
            (self._valid_request(owner_role="", idempotency_key="g-1"), "MISSING_OWNER"),
            (self._valid_request(owner_role="person@example.invalid", idempotency_key="g-2"), "ANONYMITY_VIOLATION"),
            (self._valid_request(actor_role="person@example.invalid", idempotency_key="g-3"), "ANONYMITY_VIOLATION"),
            (self._valid_request(recovery_runbook_ref="", idempotency_key="g-4"), "MISSING_RECOVERY_RUNBOOK"),
            (self._valid_request(recovery_runbook_ref="../escape.md", idempotency_key="g-5"), "INVALID_PATH"),
            (self._valid_request(recovery_runbook_ref="docs/runbooks/NoSuch.md", idempotency_key="g-6"), "RUNBOOK_NOT_FOUND"),
            (self._valid_request(slo_spec_ref="", idempotency_key="g-7"), "MISSING_SLO_SPEC"),
            (self._valid_request(slo_spec_ref="../escape.yaml", idempotency_key="g-8"), "INVALID_PATH"),
            (self._valid_request(slo_spec_ref="slo/missing.yaml", idempotency_key="g-9"), "SLO_SPEC_NOT_FOUND"),
            (self._valid_request(slo_name="missing-slo", idempotency_key="g-10"), "SLO_NOT_FOUND_IN_SPEC"),
            (self._valid_request(choreography_ref="", idempotency_key="g-11"), "MISSING_CHOREOGRAPHY_REF"),
            (self._valid_request(choreography_ref="../bad.md", idempotency_key="g-12"), "INVALID_PATH"),
            (self._valid_request(choreography_ref="docs/NO_SUCH.md", idempotency_key="g-13"), "CHOREOGRAPHY_REF_NOT_FOUND"),
            (self._valid_request(objective_target=0.0, idempotency_key="g-14"), "INVALID_OBJECTIVE_TARGET"),
            (self._valid_request(objective_target=101.0, idempotency_key="g-15"), "INVALID_OBJECTIVE_TARGET"),
            (self._valid_request(expected_version=-1, idempotency_key="g-16"), "INVALID_EXPECTED_VERSION"),
            (
                self._valid_request(
                    card_id="",
                    use_case_id="",
                    feature_set_id="",
                    feature_id="",
                    service_id="",
                    slo_name="",
                    idempotency_key="",
                ),
                "MISSING_SERVICE_ID",
            ),
        ]

        for bad_req, expected_code in bad_cases:
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(SloArchitectureGapError) as ctx:
                    service.process_ownership(bad_req)
                codes = {issue.code for issue in ctx.exception.report.issues}
                self.assertIn(expected_code, codes)
                self.assertFalse(ctx.exception.report.complete)
                self.assertFalse(ctx.exception.report.to_dict()["complete"])
                self.assertEqual(len(store.list_records()), 1)
                self.assertEqual(len(store.list_audit_entries()), 1)

    def test_state_transitions_path_guards_and_jsonl_concurrent_persistence(self) -> None:
        from service_slo_ownership.adapters import JsonlConcurrentOwnershipStore
        from service_slo_ownership.domain import (
            GENESIS_HASH,
            InvalidOwnershipTransitionError,
            OwnershipState,
            SloOwnershipAuditEntry,
            assert_valid_transition,
            is_safe_repo_relative_path,
        )

        assert_valid_transition(OwnershipState.DRAFT, OwnershipState.VALIDATED)
        assert_valid_transition(OwnershipState.VALIDATED, OwnershipState.RECORDED)
        assert_valid_transition(OwnershipState.DRAFT, OwnershipState.REJECTED)
        with self.assertRaises(InvalidOwnershipTransitionError):
            assert_valid_transition(OwnershipState.DRAFT, OwnershipState.RECORDED)
        with self.assertRaises(InvalidOwnershipTransitionError):
            assert_valid_transition(OwnershipState.RECORDED, OwnershipState.DRAFT)

        for bad_path in ("", " docs/README.md", "a\\b", "/etc/hosts", "~/x", "C:x", "a/../b", "a/\n/b"):
            self.assertFalse(is_safe_repo_relative_path(bad_path))
        self.assertTrue(is_safe_repo_relative_path("slo/svc-acc-accounts-ledger.yaml"))

        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "slo" / "ownership.jsonl"
            store = JsonlConcurrentOwnershipStore(store_path)
            service, _ = self._make_service(store=store)

            # Concurrent writes to JsonlConcurrentOwnershipStore
            batch = [
                self._valid_request(
                    service_id="svc-acc-accounts-ledger",
                    slo_name="requests-availability",
                    idempotency_key="j-1",
                ),
                self._valid_request(
                    service_id="svc-acc-accounts-ledger",
                    slo_name="requests-latency",
                    recovery_runbook_ref="docs/runbooks/SLOLatencyBudgetBurn.md",
                    idempotency_key="j-2",
                ),
            ]
            outcomes = service.process_batch_concurrent(batch, max_workers=2)
            self.assertEqual(len(outcomes), 2)
            self.assertTrue(store_path.is_file())

            # Reload from disk preserves versions, idempotency, and hash chain
            reloaded_store = JsonlConcurrentOwnershipStore(store_path)
            reloaded_service, _ = self._make_service(store=reloaded_store)
            self.assertEqual(len(reloaded_store.list_records()), 2)
            self.assertEqual(
                reloaded_store.current_version("svc-acc-accounts-ledger:requests-availability"), 1
            )
            replayed = reloaded_service.process_ownership(batch[0])
            self.assertTrue(replayed.replayed)
            self.assertTrue(reloaded_service.verify_audit_chain().valid)

            # Atomic rollback on os.replace failure leaves file clean
            fail_path = pathlib.Path(tmpdir) / "slo" / "fail.jsonl"
            fail_store = JsonlConcurrentOwnershipStore(fail_path)
            with mock.patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    fail_store.commit_atomic_cas(
                        "k1", "d1", 0, outcomes[0].record, outcomes[0].audit_entry
                    )
            self.assertFalse(fail_path.exists())
            self.assertEqual(len(fail_store.list_audit_entries()), 0)

            # Sequence / previous_hash / tamper detection
            bad_entry = SloOwnershipAuditEntry(
                sequence=99,
                previous_hash="f" * 64,
                timestamp_utc="2026-12-31T00:00:00Z",
                card_id="PLT-798",
                service_id="svc-acc-accounts-ledger",
                slo_name="requests-availability",
                version=1,
                from_state=OwnershipState.VALIDATED,
                to_state=OwnershipState.RECORDED,
                choreography_ref="docs/README.md",
                slo_spec_ref="slo/svc-acc-accounts-ledger.yaml",
                owner_role="corebanking-squad",
                recovery_runbook_ref="docs/runbooks/SLOAvailabilityBudgetBurn.md",
                actor_role="owner",
                idempotency_key="bad-seq",
                entry_hash=GENESIS_HASH,
            )
            with self.assertRaises(RuntimeError):
                reloaded_store.commit_atomic_cas("bad-seq", "abc", 1, outcomes[0].record, bad_entry)

            lines = store_path.read_text(encoding="utf-8").splitlines()
            rec = json.loads(lines[0])
            rec["entry"]["owner_role"] = "tampered-squad"
            lines[0] = json.dumps(rec, sort_keys=True)
            store_path.write_text("\n".join(lines) + "\n\n", encoding="utf-8")

            tampered_store = JsonlConcurrentOwnershipStore(store_path)
            tampered_store._entries.append(bad_entry)
            tampered_service, _ = self._make_service(store=tampered_store)
            verification = tampered_service.verify_audit_chain()
            self.assertFalse(verification.valid)
            self.assertTrue(any("tampered entry_hash" in e for e in verification.errors))
            self.assertTrue(any("sequence gap" in e for e in verification.errors))
            self.assertTrue(any("broken previous_hash" in e for e in verification.errors))

    def test_audit_repository_synthetic_gaps_config_and_cli(self) -> None:
        from service_slo_ownership.config import SloOwnershipConfig, emit_slo_ownership_log
        from scripts.validate import service_slo_ownership_check as cli

        service, store = self._make_service()
        summary1 = service.audit_repository(
            card_id="PLT-798",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            choreography_ref="docs/README.md",
            actor_role="owner",
            max_workers=4,
        )
        self.assertTrue(summary1.complete, f"Unexpected gaps: {summary1.gap_reports}")
        self.assertEqual(summary1.recorded_count, 12)
        self.assertEqual(summary1.replayed_count, 0)

        # Second identical run replays idempotently
        summary2 = service.audit_repository(
            card_id="PLT-798",
            use_case_id="UC-BA-01",
            feature_set_id="BA-FS-01",
            feature_id="BA-F01",
            choreography_ref="docs/README.md",
            actor_role="owner",
            max_workers=4,
        )
        self.assertTrue(summary2.complete)
        self.assertEqual(summary2.recorded_count, 0)
        self.assertEqual(summary2.replayed_count, 12)
        self.assertEqual(len(store.list_audit_entries()), 12)

        # Synthetic repo with missing owner & missing runbook -> reported as architecture gap
        with tempfile.TemporaryDirectory() as tmpdir:
            base = pathlib.Path(tmpdir)
            repo = base / "repo"
            (repo / "docs" / "runbooks").mkdir(parents=True)
            (repo / "slo").mkdir(parents=True)
            (repo / "docs" / "README.md").write_text("# Docs\n", encoding="utf-8")
            (repo / "slo" / "svc-unowned.yaml").write_text(
                'version: "prometheus/v1"\n'
                'service: "svc-unowned"\n'
                "slos:\n"
                '  - name: "requests-availability"\n'
                "    objective: 99.9\n",
                encoding="utf-8",
            )
            outside = base / "outside.md"
            outside.write_text("outside\n", encoding="utf-8")
            (repo / "docs" / "escape.md").symlink_to(outside)

            synth_service, _ = self._make_service(repo_root=repo)
            self.assertFalse(synth_service.evidence_repo.artifact_exists("docs/escape.md"))
            self.assertFalse(synth_service.evidence_repo.slo_exists("slo/missing.yaml", "x"))
            self.assertFalse(synth_service.evidence_repo.slo_exists("slo/svc-unowned.yaml", ""))
            synth_summary = synth_service.audit_repository(
                card_id="PLT-798",
                use_case_id="UC-BA-01",
                feature_set_id="BA-FS-01",
                feature_id="BA-F01",
                choreography_ref="docs/README.md",
                actor_role="owner",
                max_workers=2,
            )
            self.assertFalse(synth_summary.complete)
            self.assertEqual(len(synth_summary.gap_reports), 1)
            gap_codes = {i.code for i in synth_summary.gap_reports[0].issues}
            self.assertIn("MISSING_OWNER", gap_codes)
            self.assertIn("MISSING_RECOVERY_RUNBOOK", gap_codes)

        # Twelve-Factor config & JSON stdout logging
        cfg = SloOwnershipConfig.from_env(
            {"FBX_REPO_ROOT": str(ROOT), "FBX_MAX_CONCURRENCY_WORKERS": "6", "FBX_STRICT_ANONYMITY": "false"}
        )
        self.assertEqual(cfg.max_concurrency_workers, 6)
        self.assertFalse(cfg.strict_anonymity)
        for bad_env in (
            {"FBX_MAX_CONCURRENCY_WORKERS": "0"},
            {"FBX_MAX_CONCURRENCY_WORKERS": "abc"},
            {"FBX_STRICT_ANONYMITY": "maybe"},
        ):
            with self.subTest(bad_env=bad_env):
                with self.assertRaises(ValueError):
                    SloOwnershipConfig.from_env(bad_env)

        log_buf = io.StringIO()
        with redirect_stdout(log_buf):
            emit_slo_ownership_log(
                event="slo_ownership.recorded",
                card_id="PLT-798",
                objective_key="svc-acc-accounts-ledger:requests-availability",
                outcome="RECORDED",
                entry_hash="abc123",
                details={"version": 1},
            )
        parsed = json.loads(log_buf.getvalue().strip())
        self.assertEqual(parsed["event"], "slo_ownership.recorded")

        # CLI in-process & subprocess checks
        with tempfile.TemporaryDirectory() as tmpdir:
            store_path = pathlib.Path(tmpdir) / "cli-slo.jsonl"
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
                rc_ok = cli.main(["--json-log", "--workers", "4"])
            self.assertEqual(rc_ok, 0)
            self.assertTrue(store_path.is_file())
            self.assertIn("slo-ownership-audit: OK", out_buf.getvalue())

            empty_dir = pathlib.Path(tmpdir) / "empty"
            empty_dir.mkdir()
            err_empty = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {"FBX_REPO_ROOT": str(empty_dir), "FBX_AUDIT_STORE_PATH": ""},
                clear=False,
            ), mock.patch("sys.stderr", err_empty):
                rc_empty = cli.main([])
            self.assertEqual(rc_empty, 1)
            self.assertIn("no service objectives discovered", err_empty.getvalue())

            err_bad = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "FBX_REPO_ROOT": str(ROOT),
                    "FBX_CHOREOGRAPHY_REF": "docs/MISSING.md",
                    "FBX_AUDIT_STORE_PATH": "",
                },
                clear=False,
            ), mock.patch("sys.stderr", err_bad):
                rc_bad = cli.main([])
            self.assertEqual(rc_bad, 1)
            self.assertIn("slo-ownership-audit: FAIL", err_bad.getvalue())

            err_cfg = io.StringIO()
            with mock.patch.dict(
                os.environ, {"FBX_MAX_CONCURRENCY_WORKERS": "0"}, clear=False
            ), mock.patch("sys.stderr", err_cfg):
                rc_cfg = cli.main([])
            self.assertEqual(rc_cfg, 1)
            self.assertIn("slo-ownership-config: FAIL", err_cfg.getvalue())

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
