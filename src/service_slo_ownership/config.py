"""Twelve-Factor environment configuration and structured stdout logging."""
from __future__ import annotations

import json
import os
import pathlib
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

_TRUE_LITERALS = frozenset({"1", "true", "yes", "on"})
_FALSE_LITERALS = frozenset({"0", "false", "no", "off"})


def _parse_bool(raw: str | None, *, default: bool) -> bool:
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in _TRUE_LITERALS:
        return True
    if normalized in _FALSE_LITERALS:
        return False
    raise ValueError(
        "FBX_STRICT_ANONYMITY must be a boolean literal (true/false/1/0/yes/no/on/off)"
    )


def _parse_positive_int(raw: str, *, field_name: str) -> int:
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a positive integer") from exc
    if parsed <= 0:
        raise ValueError(f"{field_name} must be positive")
    return parsed


@dataclass(frozen=True)
class SloOwnershipConfig:
    """Environment-driven configuration (Twelve-Factor III)."""

    repo_root: pathlib.Path
    choreography_ref: str
    audit_store_path: pathlib.Path | None
    card_id: str
    use_case_id: str
    feature_set_id: str
    feature_id: str
    actor_role: str
    max_concurrency_workers: int
    strict_anonymity: bool

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> SloOwnershipConfig:
        env = os.environ if environ is None else environ
        raw_root = env.get("FBX_REPO_ROOT", ".")
        raw_store = env.get("FBX_AUDIT_STORE_PATH", "").strip()
        raw_workers = env.get("FBX_MAX_CONCURRENCY_WORKERS", "4").strip()
        return cls(
            repo_root=pathlib.Path(raw_root).resolve(),
            choreography_ref=env.get("FBX_CHOREOGRAPHY_REF", "docs/README.md").strip(),
            audit_store_path=pathlib.Path(raw_store).resolve() if raw_store else None,
            card_id=env.get("FBX_CARD_ID", "PLT-798").strip(),
            use_case_id=env.get("FBX_USE_CASE_ID", "UC-BA-01").strip(),
            feature_set_id=env.get("FBX_FEATURE_SET_ID", "BA-FS-01").strip(),
            feature_id=env.get("FBX_FEATURE_ID", "BA-F01").strip(),
            actor_role=env.get("FBX_ACTOR_ROLE", "owner").strip(),
            max_concurrency_workers=_parse_positive_int(
                raw_workers, field_name="FBX_MAX_CONCURRENCY_WORKERS"
            ),
            strict_anonymity=_parse_bool(env.get("FBX_STRICT_ANONYMITY"), default=True),
        )


def emit_slo_ownership_log(
    *,
    event: str,
    card_id: str,
    objective_key: str,
    outcome: str,
    entry_hash: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Emit a single JSON-lines event to stdout (Twelve-Factor XI)."""
    payload: dict[str, Any] = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "event": event,
        "card_id": card_id,
        "objective_key": objective_key,
        "outcome": outcome,
    }
    if entry_hash is not None:
        payload["entry_hash"] = entry_hash
    if details is not None:
        payload["details"] = details
    sys.stdout.write(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()
