"""Gherkin acceptance and unit tests for PLT-782 / PR #13 .gitignore guardrails rework."""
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
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.steps import plt_ba_gitignore_guardrails_steps as gherkin_steps

FEATURE_FILE = (
    ROOT
    / "tests"
    / "features"
    / "plt-ba"
    / "plt_ba_gitignore_guardrails_rework.feature"
)


class TestPlt782GherkinAcceptance(unittest.TestCase):
    """Execute all PLT-782 Gherkin scenarios end-to-end."""

    def test_feature_tags_and_all_scenarios_execute(self) -> None:
        self.assertTrue(FEATURE_FILE.is_file(), f"Missing feature: {FEATURE_FILE}")
        text = FEATURE_FILE.read_text(encoding="utf-8")
        for tag in ("@PLT-782", "@KAI-33", "@UC-BA-01", "@BA-FS-01", "@BA-F01", "@cap-rework"):
            self.assertIn(tag, text)
        executed = gherkin_steps.run_feature_file(FEATURE_FILE)
        self.assertEqual(len(executed), 3)
        for _, steps_run in executed:
            self.assertEqual(len(steps_run), 3)


class TestGitignoreGuardrailsValidator(unittest.TestCase):
    """Unit and integration tests for scripts/validate/gitignore_guardrails_check.py."""

    def _import_validator(self):
        from scripts.validate import gitignore_guardrails_check as validator

        return validator

    def test_audit_current_repository_passes_with_zero_findings(self) -> None:
        validator = self._import_validator()
        report = validator.audit_repository(ROOT)
        self.assertTrue(report.ok, f"Unexpected findings: {report.findings}")
        self.assertEqual(report.findings, ())
        self.assertEqual(report.tracked_conflicts, ())
        self.assertEqual(report.checked_ignored, len(validator.MUST_BE_IGNORED))
        self.assertEqual(report.checked_allowed, len(validator.MUST_BE_ALLOWED))
        as_dict = report.to_dict()
        self.assertTrue(as_dict["ok"])
        self.assertEqual(as_dict["tracked_conflicts"], [])

    def test_missing_gitignore_fails_closed(self) -> None:
        validator = self._import_validator()
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            report = validator.audit_repository(repo)
            self.assertFalse(report.ok)
            self.assertTrue(any("missing" in f.lower() for f in report.findings))

    def test_detects_missing_allowlist_and_tracked_conflicts(self) -> None:
        validator = self._import_validator()
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.email", "owner@example.invalid"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.name", "Platform Owner"], cwd=str(repo), check=True)

            # Copy repo .gitignore but drop allowlist exception for .env.example and track an ignored file
            raw = (ROOT / ".gitignore").read_text(encoding="utf-8")
            broken = "\n".join(
                ln for ln in raw.splitlines() if ln.strip() not in ("!.env.example", "!.env.*.example")
            ) + "\n"
            (repo / ".gitignore").write_text(broken, encoding="utf-8")
            (repo / "debug.log").write_text("tracked ignored artifact\n", encoding="utf-8")
            subprocess.run(["git", "add", "-f", ".gitignore", "debug.log"], cwd=str(repo), check=True)

            report = validator.audit_repository(repo)
            self.assertFalse(report.ok)
            self.assertIn("debug.log", report.tracked_conflicts)
            joined = "\n".join(report.findings)
            self.assertIn(".env.example", joined)
            self.assertIn("tracked file", joined.lower())

    def test_detects_unignored_required_artifact(self) -> None:
        validator = self._import_validator()
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            raw = (ROOT / ".gitignore").read_text(encoding="utf-8")
            broken = "\n".join(ln for ln in raw.splitlines() if ln.strip() != ".env") + "\n"
            (repo / ".gitignore").write_text(broken, encoding="utf-8")

            report = validator.audit_repository(repo)
            self.assertFalse(report.ok)
            self.assertTrue(any(".env" in f for f in report.findings))

    def test_cli_in_process_and_subprocess_exit_codes_and_json_log(self) -> None:
        validator = self._import_validator()

        out_buf = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {"FBX_REPO_ROOT": str(ROOT), "FBX_GITIGNORE_PATH": ".gitignore"},
            clear=False,
        ), redirect_stdout(out_buf):
            rc = validator.main(["--json-log"])
        self.assertEqual(rc, 0)
        lines = [ln for ln in out_buf.getvalue().splitlines() if ln.strip()]
        payload = json.loads(lines[0])
        self.assertTrue(payload["ok"])
        self.assertIn("gitignore-guardrails: OK", lines[-1])

        with tempfile.TemporaryDirectory() as tmpdir:
            repo = pathlib.Path(tmpdir)
            subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
            err_buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {"FBX_REPO_ROOT": str(repo), "FBX_GITIGNORE_PATH": ".gitignore"},
                clear=False,
            ), mock.patch("sys.stderr", err_buf):
                rc_fail = validator.main([])
            self.assertEqual(rc_fail, 1)
            self.assertIn("gitignore-guardrails: FAIL", err_buf.getvalue())

        cli = ROOT / "scripts" / "validate" / "gitignore_guardrails_check.py"
        proc = subprocess.run(
            [sys.executable, str(cli)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("gitignore-guardrails: OK", proc.stdout)

    def test_validate_all_script_invokes_gitignore_guardrails(self) -> None:
        validate_all = (ROOT / "scripts" / "validate" / "validate-all.sh").read_text(encoding="utf-8")
        self.assertIn("scripts/validate/gitignore_guardrails_check.py", validate_all)


if __name__ == "__main__":
    unittest.main()
