"""Concrete adapters for traceability evidence, atomic idempotent store, and UTC clock."""
from __future__ import annotations

import json
import os
import pathlib
import re
import tempfile
from datetime import datetime, timezone

from observability_traceability.domain import (
    GENESIS_HASH,
    IdempotentTraceabilityOutcome,
    TraceabilityAuditEntry,
    TraceabilityReviewRecord,
    is_safe_repo_relative_path,
)

_ALERT_RE = re.compile(r'^\s*-\s+alert:\s*"?([^"\n#]+?)"?\s*$')
_SLO_SERVICE_RE = re.compile(r'^\s*service:\s*"?([^"\n#]+?)"?\s*$')
_SLO_NAME_RE = re.compile(r'^\s*-\s+name:\s*"?([^"\n#]+?)"?\s*$')
_ALERTING_NAME_RE = re.compile(r'^\s*name:\s*"?([^"\n#]+?)"?\s*$')
_RUNBOOK_URL_RE = re.compile(r"docs/runbooks/([A-Za-z0-9_.-]+\.md)")


class SystemClock:
    """UTC ISO-8601 clock adapter."""

    def now_utc_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class RepoTraceabilityEvidenceAdapter:
    """Repository-confined adapter verifying SLO specs, rules, signals, and runbooks."""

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

    def signal_exists(self, telemetry_ref: str, signal: str) -> bool:
        if not signal or not signal.strip():
            return False
        resolved = self._resolve_confined(telemetry_ref)
        if resolved is None or not resolved.is_file():
            return False
        text = resolved.read_text(encoding="utf-8")
        if telemetry_ref.startswith("slo/") and telemetry_ref.endswith((".yaml", ".yml")):
            return any(
                m.group(1).strip() == signal
                for line in text.splitlines()
                if (m := _SLO_NAME_RE.match(line)) is not None
            )
        if telemetry_ref.endswith((".rules.yml", ".yaml", ".yml")):
            return any(
                m.group(1).strip() == signal
                for line in text.splitlines()
                if (m := _ALERT_RE.match(line)) is not None
            )
        return signal in text

    def discover_requirements(self) -> list[dict[str, str]]:
        """Discover SLO-backed and alert-backed observability requirements in the repo."""
        discovered: list[dict[str, str]] = []
        slo_dir = self._root / "slo"
        if slo_dir.is_dir():
            for path in sorted(slo_dir.glob("*.yaml")):
                discovered.extend(self._extract_slo_requirements(path))

        default_req_ref = (
            "docs/observability/PLATFORM_OBSERVABILITY.md"
            if self.artifact_exists("docs/observability/PLATFORM_OBSERVABILITY.md")
            else "docs/README.md"
        )
        rules_dir = self._root / "prometheus" / "rules"
        if rules_dir.is_dir():
            for path in sorted(rules_dir.glob("*.rules.yml")):
                discovered.extend(
                    self._extract_alert_requirements(
                        path, prefix="REQ-PROM", requirement_ref=default_req_ref
                    )
                )
        loki_dir = self._root / "deploy" / "kustomize" / "base" / "loki-rules"
        if loki_dir.is_dir():
            for path in sorted(loki_dir.glob("*.yaml")):
                if path.name == "kustomization.yaml":
                    continue
                discovered.extend(
                    self._extract_alert_requirements(
                        path, prefix="REQ-LOKI", requirement_ref=default_req_ref
                    )
                )
        return discovered

    def _extract_slo_requirements(self, path: pathlib.Path) -> list[dict[str, str]]:
        rel = path.relative_to(self._root).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        service_name = path.stem
        for line in lines:
            sm = _SLO_SERVICE_RE.match(line)
            if sm:
                service_name = sm.group(1).strip()
                break

        items: list[dict[str, str]] = []
        for idx, line in enumerate(lines):
            nm = _SLO_NAME_RE.match(line)
            if not nm:
                continue
            slo_name = nm.group(1).strip()
            end = idx + 1
            while end < len(lines) and not _SLO_NAME_RE.match(lines[end]):
                end += 1
            block_lines = lines[idx:end]
            block = "\n".join(block_lines)

            alert_name = ""
            in_alerting = False
            for bl in block_lines:
                if bl.strip().startswith("alerting:"):
                    in_alerting = True
                    continue
                if in_alerting:
                    am = _ALERTING_NAME_RE.match(bl)
                    if am:
                        alert_name = am.group(1).strip()
                        break

            rb = _RUNBOOK_URL_RE.search(block)
            verification_ref = f"docs/runbooks/{rb.group(1)}" if rb else ""
            items.append(
                {
                    "requirement_id": f"REQ-SLO-{service_name}-{slo_name}",
                    "requirement_ref": rel,
                    "telemetry_ref": f"prometheus/rules/generated/slo-{service_name}.rules.yml",
                    "telemetry_signal": alert_name,
                    "verification_ref": verification_ref,
                }
            )
        return items

    def _extract_alert_requirements(
        self, path: pathlib.Path, *, prefix: str, requirement_ref: str
    ) -> list[dict[str, str]]:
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
            verification_ref = f"docs/runbooks/{rb.group(1)}" if rb else ""
            items.append(
                {
                    "requirement_id": f"{prefix}-{path.stem}-{alert_name}",
                    "requirement_ref": requirement_ref,
                    "telemetry_ref": rel,
                    "telemetry_signal": alert_name,
                    "verification_ref": verification_ref,
                }
            )
        return items


class InMemoryIdempotentTraceabilityStore:
    """In-memory atomic idempotent traceability audit store."""

    def __init__(self) -> None:
        self._records: list[TraceabilityReviewRecord] = []
        self._entries: list[TraceabilityAuditEntry] = []
        self._idempotency: dict[str, tuple[str, IdempotentTraceabilityOutcome]] = {}

    def get_by_idempotency_key(
        self, idempotency_key: str
    ) -> tuple[str, IdempotentTraceabilityOutcome] | None:
        return self._idempotency.get(idempotency_key)

    def head_hash(self) -> str:
        return self._entries[-1].entry_hash if self._entries else GENESIS_HASH

    def next_sequence(self) -> int:
        return len(self._entries) + 1

    def commit_atomic(
        self,
        idempotency_key: str,
        payload_digest: str,
        record: TraceabilityReviewRecord,
        entry: TraceabilityAuditEntry,
    ) -> None:
        if entry.sequence != self.next_sequence() or entry.previous_hash != self.head_hash():
            raise RuntimeError("Audit chain concurrency or sequence invariant violated")
        outcome = IdempotentTraceabilityOutcome(record=record, audit_entry=entry, replayed=False)
        self._records.append(record)
        self._entries.append(entry)
        self._idempotency[idempotency_key] = (payload_digest, outcome)

    def list_records(self) -> list[TraceabilityReviewRecord]:
        return list(self._records)

    def list_audit_entries(self) -> list[TraceabilityAuditEntry]:
        return list(self._entries)


class JsonlIdempotentTraceabilityStore(InMemoryIdempotentTraceabilityStore):
    """Atomic JSONL-backed idempotent traceability store surviving process restarts."""

    def __init__(self, file_path: pathlib.Path) -> None:
        super().__init__()
        self._file_path = file_path
        if self._file_path.is_file():
            self._reload()

    def _reload(self) -> None:
        self._records.clear()
        self._entries.clear()
        self._idempotency.clear()
        for raw in self._file_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            item = json.loads(line)
            record = TraceabilityReviewRecord.from_dict(item["record"])
            entry = TraceabilityAuditEntry.from_dict(item["entry"])
            outcome = IdempotentTraceabilityOutcome(
                record=record, audit_entry=entry, replayed=False
            )
            self._records.append(record)
            self._entries.append(entry)
            self._idempotency[entry.idempotency_key] = (item["payload_digest"], outcome)

    def commit_atomic(
        self,
        idempotency_key: str,
        payload_digest: str,
        record: TraceabilityReviewRecord,
        entry: TraceabilityAuditEntry,
    ) -> None:
        if entry.sequence != self.next_sequence() or entry.previous_hash != self.head_hash():
            raise RuntimeError("Audit chain concurrency or sequence invariant violated")

        self._file_path.parent.mkdir(parents=True, exist_ok=True)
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
            dir=str(self._file_path.parent), prefix=".traceability-", suffix=".tmp"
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

        super().commit_atomic(idempotency_key, payload_digest, record, entry)
