"""How long imported evidence supports a conclusion, by evidence type.

Connector-collected evidence follows its connector's freshness SLO instead.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path
from typing import Any

from security_lakehouse.catalog import _data_root

ROOT = _data_root()
DEFAULT_EVIDENCE_VALIDITY = ROOT / "controls" / "evidence_validity.json"
SCHEMA_VERSION = "trustops.evidence_validity.v1"
MAX_VALIDITY_DAYS = 366


def load_evidence_validity(path: str | Path | None = None) -> dict[str, Any]:
    payload = json.loads(Path(path or DEFAULT_EVIDENCE_VALIDITY).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("evidence validity must be a JSON object")
    return payload


def validate_evidence_validity(path: str | Path | None = None) -> list[str]:
    payload = load_evidence_validity(path)
    errors = [] if payload.get("schema_version") == SCHEMA_VERSION else [f"schema_version must be {SCHEMA_VERSION}"]
    seen: set[str] = set()
    for index, period in enumerate(payload.get("periods") or []):
        label = f"evidence validity period {index}"
        days = period.get("validity_days")
        if type(days) is not int or not 1 <= days <= MAX_VALIDITY_DAYS:
            errors.append(f"{label} validity_days must be a whole number from 1 to {MAX_VALIDITY_DAYS}")
        if not str(period.get("reason") or "").strip():
            errors.append(f"{label} needs a reason")
        kinds = period.get("evidence_types") or []
        if not kinds:
            errors.append(f"{label} needs evidence_types")
        for kind in kinds:
            if kind in seen:
                errors.append(f"evidence type {kind} is listed more than once")
            seen.add(kind)
            if kind.startswith("*") or any(char in kind for char in "?["):
                errors.append(f"evidence type {kind} may only use a * wildcard after a fixed prefix")
    return errors


@cache
def _period_days(evidence_type: str) -> int | None:
    matches = [
        int(period["validity_days"])
        for period in load_evidence_validity()["periods"]
        if any(fnmatchcase(evidence_type, pattern) for pattern in period["evidence_types"])
    ]
    return min(matches, default=None)


def validity_days(evidence_types: Iterable[str]) -> int | None:
    """Return the shortest period, or ``None`` unless every type has one."""
    periods = [_period_days(str(kind)) for kind in evidence_types]
    known = [days for days in periods if days is not None]
    return min(known) if known and len(known) == len(periods) else None


__all__ = ["load_evidence_validity", "validate_evidence_validity", "validity_days"]
