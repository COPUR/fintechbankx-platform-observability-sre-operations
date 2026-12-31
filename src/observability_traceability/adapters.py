"""Concrete adapters for repository evidence, atomic audit storage, and UTC clock."""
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

from observability_traceability.domain import (
    GENESIS_HASH,
    AuditEntry,
    RequirementTrace,
    TraceabilityConcurrencyError,
    TraceabilityOutcome,
    is_safe_repo_relative_path,
)

_SLO_NAME_RE = re.compile(r'^\s*-\s+name:\s*"?([^"\n#]+?)"?\s*$')
_SLO_ALERT_NAME_RE = re.compile(r'^\s*name:\s*"?(SLO[A-Za-z0-9_]+)"?\s*$')
_SLO_QUERY_RE = re.compile(r"^\s*(?:error_query|total_query):\s*(.+?)\s*$")
_PROM_RULE_RE = re.compile(r'^\s*-\s+(alert|record):\s*"?([^"\n#]+?)"?\s*$')
_RUNBOOK_URL_RE = re.compile(r"docs/runbooks/([A-Za-z0-9_.-]+\.md)")


class SystemClock:
    """UTC ISO-8601 clock adapter."""

    def now_utc_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class RepoEvidenceAdapter:
    """Filesystem-backed repository evidence reader confined to repo_root."""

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

    def indicator_exists(self, source_path: str, indicator: str) -> bool:
        if not indicator or not indicator.strip():
            return False
        resolved = self._resolve_confined(source_path)
        if resolved is None or not resolved.is_file():
            return False
        text = resolved.read_text(encoding="utf-8")
        if source_path.endswith(".json"):
            return self._json_dashboard_has_indicator(text, indicator)
        if source_path.startswith("slo/") and source_path.endswith((".yaml", ".yml")):
            return self._slo_has_indicator(text, indicator)
        if source_path.endswith((".rules.yml", ".yaml", ".yml")):
            return self._rule_file_has_indicator(text, indicator)
        return indicator in text

    @staticmethod
    def _json_dashboard_has_indicator(text: str, indicator: str) -> bool:
        try:
            doc = json.loads(text)
        except json.JSONDecodeError:
            return False
        if not isinstance(doc, dict):
            return False
        if doc.get("uid") == indicator or doc.get("title") == indicator:
            return True
        for panel in doc.get("panels") or []:
            if not isinstance(panel, dict):
                continue
            if panel.get("title") == indicator:
                return True
            for target in panel.get("targets") or []:
                if isinstance(target, dict) and indicator in str(target.get("expr", "")):
                    return True
        return False

    @staticmethod
    def _slo_has_indicator(text: str, indicator: str) -> bool:
        has_query = False
        names: set[str] = set()
        for line in text.splitlines():
            m_name = _SLO_NAME_RE.match(line)
            if m_name:
                names.add(m_name.group(1).strip())
            m_alert = _SLO_ALERT_NAME_RE.match(line)
            if m_alert:
                names.add(m_alert.group(1).strip())
            if _SLO_QUERY_RE.match(line):
                has_query = True
        return has_query and indicator in names

    @staticmethod
    def _rule_file_has_indicator(text: str, indicator: str) -> bool:
        for line in text.splitlines():
            m_rule = _PROM_RULE_RE.match(line)
            if m_rule and m_rule.group(2).strip() == indicator:
                return True
        return False

    def discover_requirements(self) -> list[dict[str, str | None]]:
        """Discover SLO, Prometheus rule, Loki rule, and Grafana dashboard requirements."""
        discovered: list[dict[str, str | None]] = []
        discovered.extend(self._discover_slos())
        discovered.extend(self._discover_prometheus_rules())
        discovered.extend(self._discover_loki_rules())
        discovered.extend(self._discover_dashboards())
        return discovered

    def _discover_slos(self) -> list[dict[str, str | None]]:
        items: list[dict[str, str | None]] = []
        slo_dir = self._root / "slo"
        if not slo_dir.is_dir():
            return items
        for path in sorted(slo_dir.glob("*.yaml")):
            rel = path.relative_to(self._root).as_posix()
            text = path.read_text(encoding="utf-8")
            slo_names = [
                m.group(1).strip()
                for line in text.splitlines()
                if (m := _SLO_NAME_RE.match(line)) is not None
            ]
            has_query = any(_SLO_QUERY_RE.match(line) for line in text.splitlines())
            runbooks = _RUNBOOK_URL_RE.findall(text)
            valid_names = [name for name in slo_names if name and name != "''"]
            if not valid_names or not has_query:
                items.append(
                    {
                        "requirement_id": f"REQ-SLO-{path.stem}",
                        "source": rel,
                        "indicator": "",
                        "runbook_ref": None,
                    }
                )
                continue
            for idx, slo_name in enumerate(valid_names):
                rb = f"docs/runbooks/{runbooks[idx]}" if idx < len(runbooks) else None
                items.append(
                    {
                        "requirement_id": f"REQ-SLO-{path.stem}-{slo_name}",
                        "source": rel,
                        "indicator": slo_name,
                        "runbook_ref": rb,
                    }
                )
        return items

    def _discover_prometheus_rules(self) -> list[dict[str, str | None]]:
        items: list[dict[str, str | None]] = []
        rules_dir = self._root / "prometheus" / "rules"
        if not rules_dir.is_dir():
            return items
        for path in sorted(rules_dir.glob("*.rules.yml")):
            items.extend(self._extract_rule_requirements(path, prefix="REQ-PROM"))
        return items

    def _discover_loki_rules(self) -> list[dict[str, str | None]]:
        items: list[dict[str, str | None]] = []
        loki_dir = self._root / "deploy" / "kustomize" / "base" / "loki-rules"
        if not loki_dir.is_dir():
            return items
        for path in sorted(loki_dir.glob("*.yaml")):
            if path.name == "kustomization.yaml":
                continue
            items.extend(self._extract_rule_requirements(path, prefix="REQ-LOKI"))
        return items

    def _extract_rule_requirements(
        self, path: pathlib.Path, *, prefix: str
    ) -> list[dict[str, str | None]]:
        rel = path.relative_to(self._root).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        items: list[dict[str, str | None]] = []
        seen_names: set[str] = set()
        for idx, line in enumerate(lines):
            match = _PROM_RULE_RE.match(line)
            if not match:
                continue
            kind, name = match.group(1), match.group(2).strip()
            if name in seen_names:
                continue
            seen_names.add(name)
            runbook_ref: str | None = None
            if kind == "alert":
                block_end = idx + 1
                while block_end < len(lines) and not _PROM_RULE_RE.match(lines[block_end]):
                    block_end += 1
                block_text = "\n".join(lines[idx:block_end])
                rb_match = _RUNBOOK_URL_RE.search(block_text)
                runbook_ref = (
                    f"docs/runbooks/{rb_match.group(1)}"
                    if rb_match
                    else f"docs/runbooks/{name}.md"
                )
            items.append(
                {
                    "requirement_id": f"{prefix}-{path.stem}-{name}",
                    "source": rel,
                    "indicator": name,
                    "runbook_ref": runbook_ref,
                }
            )
        return items

    def _discover_dashboards(self) -> list[dict[str, str | None]]:
        items: list[dict[str, str | None]] = []
        dash_dir = self._root / "deploy" / "kustomize" / "base" / "grafana-dashboards"
        if not dash_dir.is_dir():
            return items
        for path in sorted(dash_dir.glob("*.json")):
            rel = path.relative_to(self._root).as_posix()
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                doc = {}
            uid = str(doc.get("uid") or "").strip() if isinstance(doc, dict) else ""
            items.append(
                {
                    "requirement_id": f"REQ-DASH-{path.stem}",
                    "source": rel,
                    "indicator": uid,
                    "runbook_ref": None,
                }
            )
        return items


class InMemoryAuditStore:
    """Thread-safe in-memory atomic audit store with CAS version guards."""

    def __init__(self) -> None:
        self._rlock = threading.RLock()
        self._traces: list[RequirementTrace] = []
        self._entries: list[AuditEntry] = []
        self._latest_by_requirement: dict[str, RequirementTrace] = {}
        self._idempotency: dict[str, tuple[str, TraceabilityOutcome]] = {}

    @contextmanager
    def lock(self) -> Iterator[None]:
        with self._rlock:
            yield

    def get_by_idempotency_key(
        self, idempotency_key: str
    ) -> tuple[str, TraceabilityOutcome] | None:
        with self._rlock:
            return self._idempotency.get(idempotency_key)

    def current_version(self, requirement_id: str) -> int:
        with self._rlock:
            latest = self._latest_by_requirement.get(requirement_id)
            return latest.version if latest is not None else 0

    def get_latest_trace(self, requirement_id: str) -> RequirementTrace | None:
        with self._rlock:
            return self._latest_by_requirement.get(requirement_id)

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
        trace: RequirementTrace,
        entry: AuditEntry,
    ) -> None:
        self.commit_atomic_cas(idempotency_key, payload_digest, None, trace, entry)

    def commit_atomic_cas(
        self,
        idempotency_key: str,
        payload_digest: str,
        expected_version: int | None,
        trace: RequirementTrace,
        entry: AuditEntry,
    ) -> None:
        with self._rlock:
            if expected_version is not None:
                actual_version = self.current_version(trace.requirement_id)
                if actual_version != expected_version:
                    raise TraceabilityConcurrencyError(
                        requirement_id=trace.requirement_id,
                        expected_version=expected_version,
                        actual_version=actual_version,
                    )
            if entry.sequence != self.next_sequence() or entry.previous_hash != self.head_hash():
                raise RuntimeError("Audit chain concurrency or sequence invariant violated")
            outcome = TraceabilityOutcome(trace=trace, audit_entry=entry, replayed=False)
            self._traces.append(trace)
            self._entries.append(entry)
            self._latest_by_requirement[trace.requirement_id] = trace
            self._idempotency[idempotency_key] = (payload_digest, outcome)

    def list_traces(self) -> list[RequirementTrace]:
        with self._rlock:
            return list(self._traces)

    def list_audit_entries(self) -> list[AuditEntry]:
        with self._rlock:
            return list(self._entries)


class JsonlAuditStore(InMemoryAuditStore):
    """Concurrency-safe JSONL audit store using RLock + flock + atomic temp-file replacement."""

    def __init__(self, file_path: pathlib.Path) -> None:
        super().__init__()
        self._file_path = file_path
        self._lock_path = file_path.with_name(file_path.name + ".lock")
        if self._file_path.is_file():
            self._reload()

    def _reload(self) -> None:
        with self._rlock:
            self._traces.clear()
            self._entries.clear()
            self._latest_by_requirement.clear()
            self._idempotency.clear()
            for raw in self._file_path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line:
                    continue
                record = json.loads(line)
                trace = RequirementTrace.from_dict(record["trace"])
                entry = AuditEntry.from_dict(record["entry"])
                outcome = TraceabilityOutcome(trace=trace, audit_entry=entry, replayed=False)
                self._traces.append(trace)
                self._entries.append(entry)
                self._latest_by_requirement[trace.requirement_id] = trace
                self._idempotency[entry.idempotency_key] = (record["payload_digest"], outcome)

    def commit_atomic_cas(
        self,
        idempotency_key: str,
        payload_digest: str,
        expected_version: int | None,
        trace: RequirementTrace,
        entry: AuditEntry,
    ) -> None:
        with self._rlock:
            if expected_version is not None:
                actual_version = self.current_version(trace.requirement_id)
                if actual_version != expected_version:
                    raise TraceabilityConcurrencyError(
                        requirement_id=trace.requirement_id,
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
                            "trace": trace.to_dict(),
                            "entry": entry.to_dict(),
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    all_content = "\n".join(existing_lines + [new_line]) + "\n"

                    fd, tmp_name = tempfile.mkstemp(
                        dir=str(self._file_path.parent), prefix=".audit-", suffix=".tmp"
                    )
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as handle:
                            handle.write(all_content)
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
                idempotency_key, payload_digest, expected_version, trace, entry
            )
