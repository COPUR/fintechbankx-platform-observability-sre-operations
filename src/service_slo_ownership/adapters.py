"""Adapters for repository SLO evidence discovery and atomic JSONL audit trail storage."""
from __future__ import annotations

import json
import os
import pathlib
import re
import tempfile
from datetime import datetime, timezone
from typing import Any

import yaml

from service_slo_ownership.domain import (
    GENESIS_HASH,
    SloOwnershipAuditEntry,
    SloOwnershipRecord,
    is_safe_repo_relative_path,
)

_REQUIRED_RUNBOOK_HEADINGS = ("## Diagnose", "## Mitigate", "## Escalate")
_RUNBOOK_REL_PATTERN = re.compile(r"(docs/runbooks/[A-Za-z0-9._-]+\.md)$")


class SystemClock:
    """UTC wall-clock adapter."""

    def now_utc_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class RepoSloEvidenceAdapter:
    """Reads and verifies SLO specs, generated rules, and recovery runbooks in a repository."""

    def __init__(self, repo_root: pathlib.Path) -> None:
        self.repo_root = repo_root.resolve()

    def _resolve_confined(self, rel_path: str) -> pathlib.Path | None:
        if not is_safe_repo_relative_path(rel_path):
            return None
        candidate = (self.repo_root / rel_path).resolve()
        try:
            candidate.relative_to(self.repo_root)
        except ValueError:  # pragma: no cover - symlink escape defence
            return None
        return candidate

    def artifact_exists(self, rel_path: str) -> bool:
        resolved = self._resolve_confined(rel_path)
        return resolved is not None and resolved.is_file()

    def alert_exists(self, generated_rule_ref: str, alert_name: str) -> bool:
        if not alert_name.strip():
            return False
        resolved = self._resolve_confined(generated_rule_ref)
        if resolved is None or not resolved.is_file():
            return False
        text = resolved.read_text(encoding="utf-8")
        return f"alert: {alert_name}" in text

    def recovery_doc_complete(self, recovery_doc_ref: str) -> bool:
        resolved = self._resolve_confined(recovery_doc_ref)
        if resolved is None or not resolved.is_file():
            return False
        text = resolved.read_text(encoding="utf-8")
        return all(heading in text for heading in _REQUIRED_RUNBOOK_HEADINGS)

    def discover_service_objectives(self) -> list[dict[str, Any]]:
        """Discover SLO specs under slo/*.yaml with owner, generated rule, and runbook."""
        slo_dir = self.repo_root / "slo"
        if not slo_dir.is_dir():
            return []

        discovered: list[dict[str, Any]] = []
        for slo_file in sorted(slo_dir.glob("*.yaml")):
            data = yaml.safe_load(slo_file.read_text(encoding="utf-8")) or {}
            service_id = str(data.get("service", "")).strip()
            labels = data.get("labels") or {}
            owner_role = str(labels.get("owner", "")).strip()
            slo_spec_ref = slo_file.relative_to(self.repo_root).as_posix()
            generated_rule_ref = f"prometheus/rules/generated/slo-{service_id}.rules.yml"

            for slo in data.get("slos") or []:
                objective_name = str(slo.get("name", "")).strip()
                objective_target = float(slo.get("objective", 0.0))
                alerting = slo.get("alerting") or {}
                alert_name = str(alerting.get("name", "")).strip()
                annotations = alerting.get("annotations") or {}
                runbook_url = str(annotations.get("runbook_url", "")).strip()
                match = _RUNBOOK_REL_PATTERN.search(runbook_url)
                recovery_doc_ref = match.group(1) if match else ""

                discovered.append(
                    {
                        "service_id": service_id,
                        "objective_name": objective_name,
                        "objective_target": objective_target,
                        "owner_role": owner_role,
                        "slo_spec_ref": slo_spec_ref,
                        "generated_rule_ref": generated_rule_ref,
                        "alert_name": alert_name,
                        "recovery_doc_ref": recovery_doc_ref,
                    }
                )
        return discovered


class InMemorySloOwnershipAuditStore:
    """In-memory append-only store for SLO ownership records and audit trail."""

    def __init__(self) -> None:
        self._records: list[SloOwnershipRecord] = []
        self._entries: list[SloOwnershipAuditEntry] = []

    def head_hash(self) -> str:
        return self._entries[-1].entry_hash if self._entries else GENESIS_HASH

    def next_sequence(self) -> int:
        return len(self._entries) + 1

    def append_atomic(
        self,
        record: SloOwnershipRecord,
        entry: SloOwnershipAuditEntry,
    ) -> None:
        if entry.sequence != self.next_sequence():
            raise RuntimeError(
                f"Audit sequence mismatch: expected {self.next_sequence()}, got {entry.sequence}"
            )
        self._records.append(record)
        self._entries.append(entry)

    def list_records(self) -> list[SloOwnershipRecord]:
        return list(self._records)

    def list_audit_entries(self) -> list[SloOwnershipAuditEntry]:
        return list(self._entries)


class JsonlSloOwnershipAuditStore(InMemorySloOwnershipAuditStore):
    """Durable JSONL-backed audit store using atomic temp-file + fsync + os.replace."""

    def __init__(self, path: pathlib.Path) -> None:
        super().__init__()
        self.path = path.resolve()
        if self.path.is_file():
            self._load_existing()

    def _load_existing(self) -> None:
        for raw_line in self.path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            payload = json.loads(line)
            record = SloOwnershipRecord.from_dict(payload["record"])
            entry = SloOwnershipAuditEntry.from_dict(payload["entry"])
            self._records.append(record)
            self._entries.append(entry)

    def append_atomic(
        self,
        record: SloOwnershipRecord,
        entry: SloOwnershipAuditEntry,
    ) -> None:
        if entry.sequence != self.next_sequence():
            raise RuntimeError(
                f"Audit sequence mismatch: expected {self.next_sequence()}, got {entry.sequence}"
            )

        self.path.parent.mkdir(parents=True, exist_ok=True)
        existing_lines: list[str] = []
        for rec, ent in zip(self._records, self._entries):
            existing_lines.append(
                json.dumps(
                    {"record": rec.to_dict(), "entry": ent.to_dict()},
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
        existing_lines.append(
            json.dumps(
                {"record": record.to_dict(), "entry": entry.to_dict()},
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        serialized = "\n".join(existing_lines) + "\n"

        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        tmp_path = pathlib.Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink()
            raise

        self._records.append(record)
        self._entries.append(entry)
