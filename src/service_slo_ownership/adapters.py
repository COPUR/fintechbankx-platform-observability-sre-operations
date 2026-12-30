"""Concrete adapters for SLO evidence, thread-safe CAS storage, and atomic JSONL persistence."""
from __future__ import annotations

import fcntl
import json
import os
import pathlib
import re
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from service_slo_ownership.domain import (
    GENESIS_HASH,
    ConcurrencyConflictError,
    SloOwnershipAuditEntry,
    SloOwnershipOutcome,
    SloOwnershipRecord,
    is_safe_repo_relative_path,
)

_SERVICE_RE = re.compile(r'^\s*service:\s*"?([^"\n#]+?)"?\s*$')
_OWNER_RE = re.compile(r'^\s*owner:\s*"?([^"\n#]+?)"?\s*$')
_SLO_NAME_RE = re.compile(r'^\s*-\s+name:\s*"?([^"\n#]+?)"?\s*$')
_OBJECTIVE_RE = re.compile(r"^\s*objective:\s*([0-9]+(?:\.[0-9]+)?)\s*$")
_RUNBOOK_URL_RE = re.compile(r"docs/runbooks/([A-Za-z0-9_.-]+\.md)")


class SystemClock:
    """UTC ISO-8601 clock adapter."""

    def now_utc_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class RepoSloEvidenceAdapter:
    """Repository-confined adapter reading Sloth SLO specs and verifying runbooks."""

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

    def slo_exists(self, slo_spec_ref: str, slo_name: str) -> bool:
        if not slo_name or not slo_name.strip():
            return False
        resolved = self._resolve_confined(slo_spec_ref)
        if resolved is None or not resolved.is_file():
            return False
        text = resolved.read_text(encoding="utf-8")
        return any(
            m.group(1).strip() == slo_name
            for line in text.splitlines()
            if (m := _SLO_NAME_RE.match(line)) is not None
        )

    def discover_service_objectives(self) -> list[dict[str, Any]]:
        """Discover every service SLO, owner, target, and recovery runbook from slo/*.yaml."""
        slo_dir = self._root / "slo"
        if not slo_dir.is_dir():
            return []

        discovered: list[dict[str, Any]] = []
        for path in sorted(slo_dir.glob("*.yaml")):
            rel = path.relative_to(self._root).as_posix()
            lines = path.read_text(encoding="utf-8").splitlines()

            service_id = path.stem
            owner_role = ""
            for line in lines:
                m_svc = _SERVICE_RE.match(line)
                if m_svc:
                    service_id = m_svc.group(1).strip()
                m_own = _OWNER_RE.match(line)
                if m_own:
                    owner_role = m_own.group(1).strip()

            slo_indices = [
                (idx, m.group(1).strip())
                for idx, line in enumerate(lines)
                if (m := _SLO_NAME_RE.match(line)) is not None
            ]
            for pos, (start_idx, slo_name) in enumerate(slo_indices):
                end_idx = (
                    slo_indices[pos + 1][0]
                    if pos + 1 < len(slo_indices)
                    else len(lines)
                )
                block = "\n".join(lines[start_idx:end_idx])
                obj_match = None
                for bline in lines[start_idx:end_idx]:
                    m_obj = _OBJECTIVE_RE.match(bline)
                    if m_obj:
                        obj_match = float(m_obj.group(1))
                        break
                rb_match = _RUNBOOK_URL_RE.search(block)
                runbook_ref = f"docs/runbooks/{rb_match.group(1)}" if rb_match else ""
                discovered.append(
                    {
                        "service_id": service_id,
                        "slo_name": slo_name,
                        "objective_target": obj_match if obj_match is not None else 0.0,
                        "slo_spec_ref": rel,
                        "owner_role": owner_role,
                        "recovery_runbook_ref": runbook_ref,
                    }
                )
        return discovered


class ThreadSafeInMemoryOwnershipStore:
    """Thread-safe in-memory ownership store with RLock serialization and CAS version guards."""

    def __init__(self) -> None:
        self._rlock = threading.RLock()
        self._records: list[SloOwnershipRecord] = []
        self._entries: list[SloOwnershipAuditEntry] = []
        self._latest_by_key: dict[str, SloOwnershipRecord] = {}
        self._idempotency: dict[str, tuple[str, SloOwnershipOutcome]] = {}

    @contextmanager
    def lock(self) -> Iterator[None]:
        with self._rlock:
            yield

    def get_by_idempotency_key(
        self, idempotency_key: str
    ) -> tuple[str, SloOwnershipOutcome] | None:
        with self._rlock:
            return self._idempotency.get(idempotency_key)

    def current_version(self, objective_key: str) -> int:
        with self._rlock:
            latest = self._latest_by_key.get(objective_key)
            return latest.version if latest is not None else 0

    def get_latest_record(self, objective_key: str) -> SloOwnershipRecord | None:
        with self._rlock:
            return self._latest_by_key.get(objective_key)

    def head_hash(self) -> str:
        with self._rlock:
            return self._entries[-1].entry_hash if self._entries else GENESIS_HASH

    def next_sequence(self) -> int:
        with self._rlock:
            return len(self._entries) + 1

    def commit_atomic_cas(
        self,
        idempotency_key: str,
        payload_digest: str,
        expected_version: int,
        record: SloOwnershipRecord,
        entry: SloOwnershipAuditEntry,
    ) -> None:
        with self._rlock:
            actual_version = self.current_version(record.objective_key)
            if actual_version != expected_version:
                raise ConcurrencyConflictError(
                    objective_key=record.objective_key,
                    expected_version=expected_version,
                    actual_version=actual_version,
                )
            if entry.sequence != self.next_sequence() or entry.previous_hash != self.head_hash():
                raise RuntimeError("Audit chain concurrency or sequence invariant violated")
            outcome = SloOwnershipOutcome(record=record, audit_entry=entry, replayed=False)
            self._records.append(record)
            self._entries.append(entry)
            self._latest_by_key[record.objective_key] = record
            self._idempotency[idempotency_key] = (payload_digest, outcome)

    def list_records(self) -> list[SloOwnershipRecord]:
        with self._rlock:
            return list(self._records)

    def list_audit_entries(self) -> list[SloOwnershipAuditEntry]:
        with self._rlock:
            return list(self._entries)


class JsonlConcurrentOwnershipStore(ThreadSafeInMemoryOwnershipStore):
    """Concurrency-safe JSONL store using RLock + flock + atomic temp-file replacement."""

    def __init__(self, file_path: pathlib.Path) -> None:
        super().__init__()
        self._file_path = file_path
        self._lock_path = file_path.with_name(file_path.name + ".lock")
        if self._file_path.is_file():
            self._reload()

    def _reload(self) -> None:
        with self._rlock:
            self._records.clear()
            self._entries.clear()
            self._latest_by_key.clear()
            self._idempotency.clear()
            for raw in self._file_path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line:
                    continue
                item = json.loads(line)
                record = SloOwnershipRecord.from_dict(item["record"])
                entry = SloOwnershipAuditEntry.from_dict(item["entry"])
                outcome = SloOwnershipOutcome(record=record, audit_entry=entry, replayed=False)
                self._records.append(record)
                self._entries.append(entry)
                self._latest_by_key[record.objective_key] = record
                self._idempotency[entry.idempotency_key] = (item["payload_digest"], outcome)

    def commit_atomic_cas(
        self,
        idempotency_key: str,
        payload_digest: str,
        expected_version: int,
        record: SloOwnershipRecord,
        entry: SloOwnershipAuditEntry,
    ) -> None:
        with self._rlock:
            actual_version = self.current_version(record.objective_key)
            if actual_version != expected_version:
                raise ConcurrencyConflictError(
                    objective_key=record.objective_key,
                    expected_version=expected_version,
                    actual_version=actual_version,
                )
            if entry.sequence != self.next_sequence() or entry.previous_hash != self.head_hash():
                raise RuntimeError("Audit chain concurrency or sequence invariant violated")

            self._file_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._lock_path, "a+", encoding="utf-8") as lock_handle:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
                try:
                    existing_lines: list[str] = []
                    if self._file_path.is_file():
                        existing_lines = [
                            ln
                            for ln in self._file_path.read_text(encoding="utf-8").splitlines()
                            if ln.strip()
                        ]
                    new_line = json.dumps(
                        {
                            "payload_digest": payload_digest,
                            "record": record.to_dict(),
                            "entry": entry.to_dict(),
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    content = "\n".join(existing_lines + [new_line]) + "\n"

                    fd, tmp_name = tempfile.mkstemp(
                        dir=str(self._file_path.parent), prefix=".slo-ownership-", suffix=".tmp"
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
                finally:
                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)

            super().commit_atomic_cas(
                idempotency_key, payload_digest, expected_version, record, entry
            )
