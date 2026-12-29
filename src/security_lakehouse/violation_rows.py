"""Open violations joined to their framework, shared by the API and workflow steps."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from security_lakehouse.assessment import build_violations
from security_lakehouse.asset_names import load_asset_names
from security_lakehouse.io import iter_jsonl, read_jsonl
from security_lakehouse.read_cache import DerivedCache, input_versions

VIOLATION_INPUTS = ("silver/normalized_events.jsonl", "gold/asset_risk.jsonl", "gold/control_posture.jsonl")
_ROWS: DerivedCache[list[dict[str, Any]]] = DerivedCache(max_entries=8, per_root=1)


def violations_with_framework(lake: Path) -> list[dict[str, Any]]:
    """Cached rows per input version. Callers must not modify them."""
    return _ROWS.get(lake, "violations", input_versions(lake, VIOLATION_INPUTS), lambda: _build(lake))


def _build(lake: Path) -> list[dict[str, Any]]:
    rows, _summary = build_violations(
        iter_jsonl(lake / "silver" / "normalized_events.jsonl", missing_ok=True), asset_names=load_asset_names(lake)
    )
    controls = {
        r["control_id"]: r for r in read_jsonl(lake / "gold/control_posture.jsonl", missing_ok=True, base_dir=lake)
    }
    return [{**row, "framework": controls.get(row["control_id"], {}).get("framework", "unknown")} for row in rows]


__all__ = ["VIOLATION_INPUTS", "violations_with_framework"]
