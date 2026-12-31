"""Concrete adapters for continuity evidence, atomic idempotent store, and UTC clock."""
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
from typing import Iterator

from failure_mode_continuity.domain import (
    GENESIS_HASH,
    AuditTrailExport,
    ConcurrencyConflictError,
    ContinuityAuditEntry,
    FailureModeReviewRecord,
    IdempotentReviewOutcome,
    is_safe_repo_relative_path,
)

_ALERT_RE = re.compile(r'^\s*-\s+alert:\s*"?([^"\n#]+?)"?\s*$')
_SLO_NAME_RE = re.compile(r'^\s*-\s+name:\s*"?([^"\n#]+?)"?\s*$')
_RUNBOOK_URL_RE = re.compile(r"docs/runbooks/([A-Za-z0-9_.-]+\.md)")


class SystemClock:
    """UTC ISO-8601 clock adapter."""

    def now_utc_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class RepoContinuityEvidenceAdapter:
    """Repository-confined adapter verifying detection rules, SLOs, runbooks, and drills."""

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

    def signal_exists(self, detection_ref: str, signal: str) -> bool:
        if not signal or not signal.strip():
            return False
        resolved = self._resolve_confined(detection_ref)
        if resolved is None or not resolved.is_file():
            return False
        text = resolved.read_text(encoding="utf-8")
        if detection_ref.startswith("slo/") and detection_ref.endswith((".yaml", ".yml")):
            return any(
                m.group(1).strip() == signal
                for line in text.splitlines()
                if (m := _SLO_NAME_RE.match(line)) is not None
            )
        if detection_ref.endswith((".rules.yml", ".yaml", ".yml")):
            return any(
                m.group(1).strip() == signal
                for line in text.splitlines()
                if (m := _ALERT_RE.match(line)) is not None
            )
        return signal in text

    def discover_failure_modes(self) -> list[dict[str, str]]:
        """Discover alert-backed failure modes across Prometheus and Loki rules."""
        discovered: list[dict[str, str]] = []
        rules_dir = self._root / "prometheus" / "rules"
        if rules_dir.is_dir():
            for path in sorted(rules_dir.glob("*.rules.yml")):
                discovered.extend(self._extract_alerts(path, prefix="FM-PROM"))
        loki_dir = self._root / "deploy" / "kustomize" / "base" / "loki-rules"
        if loki_dir.is_dir():
            for path in sorted(loki_dir.glob("*.yaml")):
                if path.name == "kustomization.yaml":
                    continue
                discovered.extend(self._extract_alerts(path, prefix="FM-LOKI"))
        return discovered

    def _extract_alerts(self, path: pathlib.Path, *, prefix: str) -> list[dict[str, str]]:
        rel = path.relative_to(self._root).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        items: list[dict[str, str]] = []
        seen: set[str] = set()
        for idx, line in enumerate(lines):
            m = _ALERT_RE.match(line)
            if not m:
                continue
            alert_name = m.group(1).strip()
            if alert_name in seen:
                continue
            seen.add(alert_name)
            end = idx + 1
            while end < len(lines) and not _ALERT_RE.match(lines[end]):
                end += 1
            block = "\n".join(lines[idx:end])
            rb = _RUNBOOK_URL_RE.search(block)
            recovery_ref = f"docs/runbooks/{rb.group(1)}" if rb else ""
            items.append(
                {
                    "failure_mode_id": f"{prefix}-{path.stem}-{alert_name}",
                    "detection_ref": rel,
                    "detection_signal": alert_name,
                    "recovery_ref": recovery_ref,
                }
            )
        return items


class InMemoryIdempotentAuditStore:
    """Thread-safe in-memory atomic idempotent audit store with CAS version guards."""

    def __init__(self) -> None:
        self._rlock = threading.RLock()
        self._records: list[FailureModeReviewRecord] = []
        self._entries: list[ContinuityAuditEntry] = []
        self._latest_by_failure_mode: dict[str, FailureModeReviewRecord] = {}
        self._idempotency: dict[str, tuple[str, IdempotentReviewOutcome]] = {}

    @contextmanager
    def lock(self) -> Iterator[None]:
        with self._rlock:
            yield

    def get_by_idempotency_key(
        self, idempotency_key: str
    ) -> tuple[str, IdempotentReviewOutcome] | None:
        with self._rlock:
            return self._idempotency.get(idempotency_key)

    def current_version(self, failure_mode_id: str) -> int:
        with self._rlock:
            latest = self._latest_by_failure_mode.get(failure_mode_id)
            return latest.version if latest is not None else 0

    def get_latest_record(self, failure_mode_id: str) -> FailureModeReviewRecord | None:
        with self._rlock:
            return self._latest_by_failure_mode.get(failure_mode_id)

    def head_hash(self) -> str:
        with self._rlock:
            return self._entries[-1].entry_hash if self._entries else GENESIS_HASH

    def next_sequence(self) -> int:
        with self._rlock:
            return len(self._entries) + 1

    def commit_atomic(
        self,
        idempotency_key: str,
        payload_digest: str,
        record: FailureModeReviewRecord,
        entry: ContinuityAuditEntry,
    ) -> None:
        self.commit_atomic_cas(idempotency_key, payload_digest, None, record, entry)

    def commit_atomic_cas(
        self,
        idempotency_key: str,
        payload_digest: str,
        expected_version: int | None,
        record: FailureModeReviewRecord,
        entry: ContinuityAuditEntry,
    ) -> None:
        with self._rlock:
            if expected_version is not None:
                actual_version = self.current_version(record.failure_mode_id)
                if actual_version != expected_version:
                    raise ConcurrencyConflictError(
                        failure_mode_id=record.failure_mode_id,
                        expected_version=expected_version,
                        actual_version=actual_version,
                    )
            if entry.sequence != self.next_sequence() or entry.previous_hash != self.head_hash():
                raise RuntimeError("Audit chain concurrency or sequence invariant violated")
            outcome = IdempotentReviewOutcome(record=record, audit_entry=entry, replayed=False)
            self._records.append(record)
            self._entries.append(entry)
            self._latest_by_failure_mode[record.failure_mode_id] = record
            self._idempotency[idempotency_key] = (payload_digest, outcome)

    def list_records(self) -> list[FailureModeReviewRecord]:
        with self._rlock:
            return list(self._records)

    def list_audit_entries(self) -> list[ContinuityAuditEntry]:
        with self._rlock:
            return list(self._entries)


class JsonlIdempotentAuditStore(InMemoryIdempotentAuditStore):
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
            self._latest_by_failure_mode.clear()
            self._idempotency.clear()
            for raw in self._file_path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line:
                    continue
                item = json.loads(line)
                record = FailureModeReviewRecord.from_dict(item["record"])
                entry = ContinuityAuditEntry.from_dict(item["entry"])
                outcome = IdempotentReviewOutcome(record=record, audit_entry=entry, replayed=False)
                self._records.append(record)
                self._entries.append(entry)
                self._latest_by_failure_mode[record.failure_mode_id] = record
                self._idempotency[entry.idempotency_key] = (item["payload_digest"], outcome)

    def commit_atomic_cas(
        self,
        idempotency_key: str,
        payload_digest: str,
        expected_version: int | None,
        record: FailureModeReviewRecord,
        entry: ContinuityAuditEntry,
    ) -> None:
        with self._rlock:
            if expected_version is not None:
                actual_version = self.current_version(record.failure_mode_id)
                if actual_version != expected_version:
                    raise ConcurrencyConflictError(
                        failure_mode_id=record.failure_mode_id,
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
                        dir=str(self._file_path.parent), prefix=".continuity-", suffix=".tmp"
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


class JsonAuditTrailExporter:
    """Atomic JSON file exporter and reader for tamper-evident audit trail bundles."""

    def write_export(self, file_path: pathlib.Path, export: AuditTrailExport) -> None:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(export.to_dict(), sort_keys=True, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(file_path.parent), prefix=".audit-export-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, file_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def read_export(self, file_path: pathlib.Path) -> AuditTrailExport:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
        return AuditTrailExport.from_dict(raw)
