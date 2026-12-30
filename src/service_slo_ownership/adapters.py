"""Concrete adapters for SLO evidence, atomic JSONL audit store, and UTC clock."""
from __future__ import annotations

import json
import os
import pathlib
import re
import tempfile
from datetime import datetime, timezone
from typing import Any

from service_slo_ownership.domain import (
    GENESIS_HASH,
    OwnershipAuditEntry,
    ServiceSloOwnershipRecord,
    is_safe_repo_relative_path,
)

_SERVICE_RE = re.compile(r'^\s*service:\s*"?([^"\n#]+?)"?\s*$')
_LABEL_SERVICE_ID_RE = re.compile(r'^\s*service_id:\s*"?([^"\n#]+?)"?\s*$')
_LABEL_NAMESPACE_RE = re.compile(r'^\s*namespace:\s*"?([^"\n#]+?)"?\s*$')
_LABEL_OWNER_RE = re.compile(r'^\s*owner:\s*"?([^"\n#]+?)"?\s*$')
_SLO_NAME_RE = re.compile(r'^\s*-\s+name:\s*"?([^"\n#]+?)"?\s*$')
_OBJECTIVE_RE = re.compile(r"^\s*objective:\s*([0-9]+(?:\.[0-9]+)?)\s*$")
_RUNBOOK_URL_RE = re.compile(r"docs/runbooks/([A-Za-z0-9_.-]+\.md)")
_REQUIRED_RUNBOOK_HEADINGS = ("## Diagnose", "## Mitigate", "## Escalate")


class SystemClock:
    """UTC ISO-8601 clock adapter."""

    def now_utc_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class RepoSloEvidenceAdapter:
    """Repository-confined adapter verifying Sloth SLO specs and recovery runbooks."""

    def __init__(self, repo_root: pathlib.Path) -> None:
        self._root = repo_root.resolve()

    def _resolve_confined(self, rel_path: str) -> pathlib.Path | None:
        if not is_safe_repo_relative_path(rel_path):
            return None
        candidate = (self._root / rel_path).resolve()
        try:
            candidate.relative_to(self._root)
        except ValueError:
            return None
        return candidate

    def artifact_exists(self, rel_path: str) -> bool:
        resolved = self._resolve_confined(rel_path)
        return resolved is not None and resolved.is_file()

    def _parse_slo_file(self, path: pathlib.Path) -> list[dict[str, Any]]:
        rel = path.relative_to(self._root).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        service_id = ""
        namespace = ""
        owner_role = ""

        for line in lines:
            if not service_id and (m := _LABEL_SERVICE_ID_RE.match(line)):
                service_id = m.group(1).strip()
            elif not service_id and (m := _SERVICE_RE.match(line)):
                service_id = m.group(1).strip()
            if not namespace and (m := _LABEL_NAMESPACE_RE.match(line)):
                namespace = m.group(1).strip()
            if not owner_role and (m := _LABEL_OWNER_RE.match(line)):
                owner_role = m.group(1).strip()

        items: list[dict[str, Any]] = []
        for idx, line in enumerate(lines):
            m = _SLO_NAME_RE.match(line)
            if not m:
                continue
            slo_name = m.group(1).strip()
            end = idx + 1
            while end < len(lines) and not _SLO_NAME_RE.match(lines[end]):
                end += 1
            block_lines = lines[idx:end]
            objective_pct = 0.0
            for bl in block_lines:
                om = _OBJECTIVE_RE.match(bl)
                if om:
                    objective_pct = float(om.group(1))
                    break
            block = "\n".join(block_lines)
            rb = _RUNBOOK_URL_RE.search(block)
            recovery_runbook_ref = f"docs/runbooks/{rb.group(1)}" if rb else ""
            items.append(
                {
                    "service_id": service_id,
                    "namespace": namespace,
                    "owner_role": owner_role,
                    "slo_name": slo_name,
                    "objective_pct": objective_pct,
                    "slo_spec_ref": rel,
                    "recovery_runbook_ref": recovery_runbook_ref,
                }
            )
        return items

    def slo_spec_matches(
        self,
        slo_spec_ref: str,
        *,
        service_id: str,
        owner_role: str,
        slo_name: str,
    ) -> bool:
        resolved = self._resolve_confined(slo_spec_ref)
        if resolved is None or not resolved.is_file():
            return False
        parsed = self._parse_slo_file(resolved)
        return any(
            item["service_id"] == service_id
            and item["owner_role"] == owner_role
            and item["slo_name"] == slo_name
            for item in parsed
        )

    def runbook_has_recovery_sections(self, runbook_ref: str) -> bool:
        resolved = self._resolve_confined(runbook_ref)
        if resolved is None or not resolved.is_file():
            return False
        text = resolved.read_text(encoding="utf-8")
        return all(heading in text for heading in _REQUIRED_RUNBOOK_HEADINGS)

    def discover_service_slos(self) -> list[dict[str, Any]]:
        """Discover all Sloth SLO specifications in slo/*.yaml."""
        slo_dir = self._root / "slo"
        if not slo_dir.is_dir():
            return []
        discovered: list[dict[str, Any]] = []
        for path in sorted(slo_dir.glob("*.yaml")):
            discovered.extend(self._parse_slo_file(path))
        return discovered


class InMemoryOwnershipAuditStore:
    """In-memory atomic ownership audit store."""

    def __init__(self) -> None:
        self._records: list[ServiceSloOwnershipRecord] = []
        self._entries: list[OwnershipAuditEntry] = []

    def head_hash(self) -> str:
        return self._entries[-1].entry_hash if self._entries else GENESIS_HASH

    def next_sequence(self) -> int:
        return len(self._entries) + 1

    def commit_atomic(
        self,
        record: ServiceSloOwnershipRecord,
        entry: OwnershipAuditEntry,
    ) -> None:
        if entry.sequence != self.next_sequence() or entry.previous_hash != self.head_hash():
            raise RuntimeError("Audit chain concurrency or sequence invariant violated")
        self._records.append(record)
        self._entries.append(entry)

    def list_records(self) -> list[ServiceSloOwnershipRecord]:
        return list(self._records)

    def list_audit_entries(self) -> list[OwnershipAuditEntry]:
        return list(self._entries)


class JsonlOwnershipAuditStore(InMemoryOwnershipAuditStore):
    """Atomic JSONL-backed ownership audit store surviving process restarts."""

    def __init__(self, file_path: pathlib.Path) -> None:
        super().__init__()
        self._file_path = file_path
        if self._file_path.is_file():
            self._reload()

    def _reload(self) -> None:
        self._records.clear()
        self._entries.clear()
        for raw in self._file_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            item = json.loads(line)
            self._records.append(ServiceSloOwnershipRecord.from_dict(item["record"]))
            self._entries.append(OwnershipAuditEntry.from_dict(item["entry"]))

    def commit_atomic(
        self,
        record: ServiceSloOwnershipRecord,
        entry: OwnershipAuditEntry,
    ) -> None:
        if entry.sequence != self.next_sequence() or entry.previous_hash != self.head_hash():
            raise RuntimeError("Audit chain concurrency or sequence invariant violated")

        self._file_path.parent.mkdir(parents=True, exist_ok=True)
        existing_lines: list[str] = []
        if self._file_path.is_file():
            existing_lines = [
                ln for ln in self._file_path.read_text(encoding="utf-8").splitlines() if ln.strip()
            ]
        new_line = json.dumps(
            {
                "record": record.to_dict(),
                "entry": entry.to_dict(),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        content = "\n".join([*existing_lines, new_line]) + "\n"

        fd, tmp_name = tempfile.mkstemp(
            dir=str(self._file_path.parent),
            prefix=f".{self._file_path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self._file_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        super().commit_atomic(record, entry)
