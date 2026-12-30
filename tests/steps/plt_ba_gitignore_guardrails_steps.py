"""Executable Gherkin step definitions for PLT-782 / PR #13 .gitignore guardrails rework."""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

WORKFLOW_EXPECTED_JOBS: dict[str, int] = {
    "observability-validation.yml": 2,
    "publication-guardrails.yml": 3,
    "required-gates.yml": 3,
    "strict-mtls-enforcement.yml": 1,
}

EXPECTED_RUNS_ON = (
    "${{ github.event.repository.private && "
    "fromJSON('[\"self-hosted\",\"linux\",\"copur-free\"]') || 'ubuntu-latest' }}"
)


@dataclass
class ScenarioContext:
    """Per-scenario state for PLT-782 Gherkin execution."""

    repo_root: pathlib.Path = ROOT
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    report: Any = None
    exit_code: int = -1
    workflow_results: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    executed_steps: list[str] = field(default_factory=list)

    def cleanup(self) -> None:
        if self.temp_dir is not None:
            self.temp_dir.cleanup()
            self.temp_dir = None


def _load_validator():
    from scripts.validate import gitignore_guardrails_check as validator

    return validator


def step_given_repo_gitignore(ctx: ScenarioContext, filename: str) -> None:
    target = ctx.repo_root / filename
    if not target.is_file():
        raise AssertionError(f"Missing file: {target}")


def step_when_validator_audits_repo(ctx: ScenarioContext) -> None:
    validator = _load_validator()
    ctx.report = validator.audit_repository(ctx.repo_root)


def step_then_guardrails_pass(ctx: ScenarioContext) -> None:
    if ctx.report is None or not ctx.report.ok:
        findings = getattr(ctx.report, "findings", None)
        raise AssertionError(f"Expected clean gitignore guardrails audit, got findings: {findings}")
    if ctx.report.tracked_conflicts:
        raise AssertionError(f"Unexpected tracked conflicts: {ctx.report.tracked_conflicts}")
    if ctx.report.checked_ignored < 10 or ctx.report.checked_allowed < 4:
        raise AssertionError(
            f"Insufficient ignore/allow probes verified: {ctx.report.checked_ignored}/{ctx.report.checked_allowed}"
        )


def step_given_incomplete_synthetic_repo(ctx: ScenarioContext) -> None:
    ctx.temp_dir = tempfile.TemporaryDirectory()
    synth = pathlib.Path(ctx.temp_dir.name)
    subprocess.run(["git", "init", "-q"], cwd=str(synth), check=True)
    (synth / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    ctx.repo_root = synth


def step_when_validator_audits_synthetic(ctx: ScenarioContext) -> None:
    validator = _load_validator()
    ctx.report = validator.audit_repository(ctx.repo_root)
    ctx.exit_code = 0 if ctx.report.ok else 1


def step_then_fails_closed(ctx: ScenarioContext) -> None:
    if ctx.report is None or ctx.report.ok or ctx.exit_code == 0:
        raise AssertionError("Expected fail-closed non-zero audit result for incomplete .gitignore")
    joined = "\n".join(ctx.report.findings)
    if "marker" not in joined.lower() or ".env" not in joined:
        raise AssertionError(f"Expected missing marker and .env findings, got: {ctx.report.findings}")


def step_given_workflows_dir(ctx: ScenarioContext, rel_dir: str) -> None:
    wf_dir = ctx.repo_root / rel_dir
    if not wf_dir.is_dir():
        raise AssertionError(f"Workflow directory missing: {wf_dir}")


def step_when_workflows_evaluated(ctx: ScenarioContext) -> None:
    wf_dir = ctx.repo_root / ".github" / "workflows"
    results: dict[str, list[tuple[str, str]]] = {}
    for wf_name in WORKFLOW_EXPECTED_JOBS:
        lines = (wf_dir / wf_name).read_text(encoding="utf-8").splitlines()
        in_jobs = False
        current_job: str | None = None
        found: list[tuple[str, str]] = []
        for line in lines:
            if line == "jobs:":
                in_jobs = True
                continue
            if not in_jobs:
                continue
            if line and not line.startswith(" "):
                break
            m_job = re.match(r"^  ([a-zA-Z0-9_-]+):\s*$", line)
            if m_job:
                current_job = m_job.group(1)
                continue
            m_run = re.match(r"^    runs-on:\s*(.+?)\s*$", line)
            if m_run and current_job is not None:
                found.append((current_job, m_run.group(1)))
        results[wf_name] = found
    ctx.workflow_results = results


def step_then_free_ci_and_unit_tests(ctx: ScenarioContext) -> None:
    total = 0
    for wf_name, expected_count in WORKFLOW_EXPECTED_JOBS.items():
        jobs = ctx.workflow_results.get(wf_name, [])
        if len(jobs) != expected_count:
            raise AssertionError(f"{wf_name}: expected {expected_count} jobs, found {len(jobs)}")
        for job_id, expr in jobs:
            total += 1
            if expr != EXPECTED_RUNS_ON:
                raise AssertionError(
                    f"{wf_name}:{job_id} runs-on is {expr!r}, expected {EXPECTED_RUNS_ON!r}"
                )
    if total != 9:
        raise AssertionError(f"Expected 9 workflow jobs across 4 files, found {total}")
    req_gates = (ctx.repo_root / ".github" / "workflows" / "required-gates.yml").read_text(encoding="utf-8")
    if "python3 -m unittest discover -s tests -v" not in req_gates:
        raise AssertionError("required-gates.yml ci/test must run python3 -m unittest discover -s tests -v")


STEP_PATTERNS: list[tuple[re.Pattern[str], Any]] = [
    (
        re.compile(r'^the repository root contains "([^"]+)" with guardrail markers$'),
        step_given_repo_gitignore,
    ),
    (
        re.compile(r"^the gitignore guardrails validator audits the repository$"),
        step_when_validator_audits_repo,
    ),
    (
        re.compile(
            r"^all required artifact patterns are ignored, allowlist exceptions stay unignored, and zero tracked files conflict$"
        ),
        step_then_guardrails_pass,
    ),
    (
        re.compile(r'^a synthetic repository whose "\.gitignore" omits required secret and build guardrails$'),
        step_given_incomplete_synthetic_repo,
    ),
    (
        re.compile(r"^the gitignore guardrails validator audits that repository$"),
        step_when_validator_audits_synthetic,
    ),
    (
        re.compile(r"^it fails closed with explicit findings and non-zero status$"),
        step_then_fails_closed,
    ),
    (
        re.compile(r'^the repository GitHub Actions workflows under "([^"]+)"$'),
        step_given_workflows_dir,
    ),
    (
        re.compile(r"^the workflow runner policy is evaluated for public and private visibility$"),
        step_when_workflows_evaluated,
    ),
    (
        re.compile(
            r"^every job uses free ubuntu-latest when public, free self-hosted copur-free when private, and runs unit tests$"
        ),
        step_then_free_ci_and_unit_tests,
    ),
]


def parse_feature_scenarios(feature_path: pathlib.Path) -> list[tuple[str, list[str]]]:
    """Parse Scenario headings and step lines from a Gherkin feature file."""
    scenarios: list[tuple[str, list[str]]] = []
    current_name: str | None = None
    current_steps: list[str] = []

    for raw_line in feature_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("@"):
            continue
        if line.startswith("Scenario:"):
            if current_name is not None:
                scenarios.append((current_name, current_steps))
            current_name = line.split("Scenario:", 1)[1].strip()
            current_steps = []
        elif re.match(r"^(Given|When|Then|And|But)\s+", line):
            current_steps.append(re.sub(r"^(Given|When|Then|And|But)\s+", "", line))

    if current_name is not None:
        scenarios.append((current_name, current_steps))
    return scenarios


def run_feature_file(feature_path: pathlib.Path) -> list[tuple[str, list[str]]]:
    """Execute every scenario and step in the Gherkin feature file."""
    scenarios = parse_feature_scenarios(feature_path)
    if not scenarios:
        raise AssertionError(f"No scenarios found in {feature_path}")

    executed: list[tuple[str, list[str]]] = []
    for scenario_name, step_lines in scenarios:
        ctx = ScenarioContext()
        try:
            for step_text in step_lines:
                matched = False
                for pattern, handler in STEP_PATTERNS:
                    m = pattern.match(step_text)
                    if m:
                        handler(ctx, *m.groups())
                        ctx.executed_steps.append(step_text)
                        matched = True
                        break
                if not matched:
                    raise AssertionError(
                        f"Unmatched Gherkin step in scenario '{scenario_name}': {step_text}"
                    )
            executed.append((scenario_name, ctx.executed_steps))
        finally:
            ctx.cleanup()
    return executed
