#!/usr/bin/env python3
"""Validate compile, runtime, and secret .gitignore guardrails (KAI-33 / PLT-782).

Reads configuration from environment variables (Twelve-Factor III):
  FBX_REPO_ROOT       Repository root directory (default: .)
  FBX_GITIGNORE_PATH  Repo-relative .gitignore path (default: .gitignore)
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

START_MARKER = "# >>> COMPILE & RUNTIME ARTIFACTS GUARDRAILS >>>"
END_MARKER = "# <<< COMPILE & RUNTIME ARTIFACTS GUARDRAILS <<<"

REQUIRED_PATTERNS: tuple[str, ...] = (
    "*.class",
    "**/build/",
    "!**/src/**/build/",
    "**/target/",
    "*.jar",
    "!**/gradle/wrapper/gradle-wrapper.jar",
    ".idea/",
    ".vscode/",
    "__pycache__/",
    "*.py[cod]",
    ".venv/",
    "node_modules/",
    ".DS_Store",
    "*.log",
    ".env",
    ".env.*",
    "!.env.example",
    "!.env.*.example",
)

MUST_BE_IGNORED: tuple[str, ...] = (
    "build/validate/alertmanager.yaml",
    "build/tools/bin/promtool",
    "app/target/service.jar",
    "Foo.class",
    "src/__pycache__/module.cpython-312.pyc",
    ".venv/bin/python",
    "node_modules/pkg/index.js",
    ".idea/workspace.xml",
    ".DS_Store",
    "runtime.log",
    ".env",
    ".env.production",
)

MUST_BE_ALLOWED: tuple[str, ...] = (
    ".env.example",
    ".env.local.example",
    "gradle/wrapper/gradle-wrapper.jar",
    "src/demo/build/config.txt",
    "scripts/ide/bin/helper.sh",
    "scripts/validate/validate-all.sh",
    "docs/README.md",
)


@dataclass(frozen=True)
class GuardrailsAuditReport:
    """Immutable audit result for repository .gitignore guardrails."""

    repo_root: str
    gitignore_path: str
    ok: bool
    checked_ignored: int
    checked_allowed: int
    tracked_conflicts: tuple[str, ...]
    findings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "event": "gitignore.guardrails_audit",
            "gitignore_path": self.gitignore_path,
            "ok": self.ok,
            "checked_ignored": self.checked_ignored,
            "checked_allowed": self.checked_allowed,
            "tracked_conflicts": list(self.tracked_conflicts),
            "findings": list(self.findings),
        }


def _git_is_ignored(repo_root: pathlib.Path, rel_path: str) -> bool:
    proc = subprocess.run(
        ["git", "check-ignore", "--no-index", rel_path],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


def _git_tracked_conflicts(repo_root: pathlib.Path) -> tuple[str, ...]:
    proc = subprocess.run(
        ["git", "ls-files", "-c", "-i", "--exclude-standard"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return ()
    return tuple(sorted(ln.strip() for ln in proc.stdout.splitlines() if ln.strip()))


def audit_repository(
    repo_root: pathlib.Path, gitignore_rel: str = ".gitignore"
) -> GuardrailsAuditReport:
    """Audit .gitignore markers, required patterns, live ignore rules, and tracked conflicts."""
    root = repo_root.resolve()
    gi_path = root / gitignore_rel
    findings: list[str] = []

    if not gi_path.is_file():
        findings.append(f"{gitignore_rel}: file is missing")
        return GuardrailsAuditReport(
            repo_root=str(root),
            gitignore_path=gitignore_rel,
            ok=False,
            checked_ignored=0,
            checked_allowed=0,
            tracked_conflicts=(),
            findings=tuple(findings),
        )

    lines = [ln.strip() for ln in gi_path.read_text(encoding="utf-8").splitlines()]
    line_set = set(lines)

    if START_MARKER not in line_set or END_MARKER not in line_set:
        findings.append(f"{gitignore_rel}: guardrail block markers are missing")

    for pattern in REQUIRED_PATTERNS:
        if pattern not in line_set:
            findings.append(f"{gitignore_rel}: missing required guardrail pattern '{pattern}'")

    for probe in MUST_BE_IGNORED:
        if not _git_is_ignored(root, probe):
            findings.append(f"{gitignore_rel}: artifact path '{probe}' is not ignored")

    for probe in MUST_BE_ALLOWED:
        if _git_is_ignored(root, probe):
            findings.append(f"{gitignore_rel}: allowlisted path '{probe}' is unexpectedly ignored")

    conflicts = _git_tracked_conflicts(root)
    for tracked in conflicts:
        findings.append(f"{gitignore_rel}: shadows already-tracked file '{tracked}'")

    return GuardrailsAuditReport(
        repo_root=str(root),
        gitignore_path=gitignore_rel,
        ok=len(findings) == 0,
        checked_ignored=len(MUST_BE_IGNORED),
        checked_allowed=len(MUST_BE_ALLOWED),
        tracked_conflicts=conflicts,
        findings=tuple(findings),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json-log",
        action="store_true",
        help="Emit a structured JSON summary line to stdout",
    )
    args = parser.parse_args(argv)

    repo_root = pathlib.Path(os.environ.get("FBX_REPO_ROOT", ".")).resolve()
    gitignore_rel = os.environ.get("FBX_GITIGNORE_PATH", ".gitignore").strip() or ".gitignore"
    report = audit_repository(repo_root, gitignore_rel=gitignore_rel)

    if args.json_log:
        sys.stdout.write(json.dumps(report.to_dict(), sort_keys=True, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    if not report.ok:
        for finding in report.findings:
            print(f"gitignore-guardrails: FAIL {finding}", file=sys.stderr)
        return 1

    print(
        f"gitignore-guardrails: OK ({len(REQUIRED_PATTERNS)} patterns, "
        f"{report.checked_ignored} ignored probes, {report.checked_allowed} allowed probes, "
        f"0 tracked conflicts)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
