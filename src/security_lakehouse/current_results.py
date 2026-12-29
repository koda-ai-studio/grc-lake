"""Stored results judged again at read time once evidence has passed its limit.

A pipeline run seals its framework (CCF) results and freshness records for the
moment it ran. Evidence keeps ageing afterwards, so a live read checks when the
evidence last changed freshness status. Until the first change after the run,
the sealed result is still right and is served as stored. After it, the same
evaluator runs over the sealed evidence, safeguards and controls at that change,
once per change. Sealed files are never rewritten, and readers of a snapshot or
a frozen export ask for the sealed result instead.
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import weakref
from bisect import bisect_right
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from security_lakehouse.connectors import DEFAULT_CONNECTOR_CATALOG
from security_lakehouse.evidence_freshness import freshness_status_changes, refresh_record
from security_lakehouse.generations import generation_reader, pinned_path
from security_lakehouse.io import file_version, iter_jsonl, read_json, read_jsonl
from security_lakehouse.jsontypes import JsonObject
from security_lakehouse.models import parse_event_time, utc_iso
from security_lakehouse.read_cache import DerivedCache, input_versions
from security_lakehouse.vocabulary import ControlVerdict

__all__ = [
    "CurrentAssessment",
    "current_assessment",
    "current_freshness",
    "freshness_refresher",
    "reevaluation_time",
]

_FRESHNESS = "gold/evidence_freshness.jsonl"
_ASSESSMENT = "gold/ccf_assessment.json"
_EVENTS = "silver/normalized_events.jsonl"
_CATALOGS = ("catalog/safeguards.json", "catalog/control_map.json")
_WITHHELD_REASON = "Evidence freshness changed after this result was stored; run the pipeline to evaluate it again."


def _utcnow() -> datetime:
    return datetime.now(UTC)


class CurrentAssessment:
    """One re-evaluated assessment, held as a private SQLite projection that is removed with it."""

    def __init__(self, assessment: JsonObject) -> None:
        from security_lakehouse.ccf_queries import write_projection

        directory = tempfile.mkdtemp(prefix="grc-lake-ccf-")
        weakref.finalize(self, shutil.rmtree, directory, ignore_errors=True)
        self.path = Path(directory).resolve() / "assessment.sqlite"
        with closing(sqlite3.connect(self.path)) as connection:
            write_projection(connection, assessment)
            connection.commit()


_CHANGES: DerivedCache[tuple[datetime, ...]] = DerivedCache(max_entries=16, per_root=1)
_ASSESSMENTS: DerivedCache[CurrentAssessment] = DerivedCache(max_entries=8, per_root=1)


def _changes_after_evaluation(lake: Path) -> tuple[datetime, ...]:
    evaluated_at: datetime | None = None
    changes: set[datetime] = set()
    for record in iter_jsonl(lake / _FRESHNESS, missing_ok=True, base_dir=lake):
        if evaluated_at is None and record.get("evaluated_at"):
            evaluated_at = parse_event_time(str(record["evaluated_at"])).astimezone(UTC)
        changes.update(freshness_status_changes(record))
    return tuple(sorted(change for change in changes if evaluated_at is not None and change > evaluated_at))


@generation_reader
def reevaluation_time(lake: str | Path) -> datetime | None:
    """When evidence last changed freshness status since the sealed run; ``None`` while nothing has.

    Every live reader judges at this instant rather than at its own clock: no
    status differs between the two, so all readers and workers agree.
    """
    lake = Path(lake)
    changes = _CHANGES.get(
        lake, "changes", input_versions(lake, (_FRESHNESS,)), lambda: _changes_after_evaluation(lake)
    )
    passed = bisect_right(changes, _utcnow())
    return changes[passed - 1] if passed else None


def freshness_refresher(lake: str | Path) -> Callable[[JsonObject], JsonObject]:
    """How to bring one stored freshness record up to date, for readers that stream or page them."""
    moment = reevaluation_time(lake)
    return (lambda row: row) if moment is None else (lambda row: refresh_record(row, moment))


@generation_reader
def current_freshness(lake: str | Path) -> list[JsonObject]:
    """Stored freshness records in file order, with each status as it stands now."""
    lake = Path(lake)
    refresh = freshness_refresher(lake)
    return [refresh(row) for row in iter_jsonl(lake / _FRESHNESS, missing_ok=True, base_dir=lake)]


@generation_reader
def current_assessment(lake: str | Path) -> CurrentAssessment | None:
    """The re-evaluated assessment, or ``None`` while the sealed one still holds."""
    lake = Path(lake)
    moment = reevaluation_time(lake)
    if moment is None or not pinned_path(lake / _ASSESSMENT).is_file():
        return None
    version = (
        input_versions(lake, (_EVENTS, _ASSESSMENT, *_CATALOGS)),
        file_version(DEFAULT_CONNECTOR_CATALOG),
        moment,
    )
    return _ASSESSMENTS.get(lake, "ccf", version, lambda: CurrentAssessment(_evaluate(lake, moment)))


def _evaluate(lake: Path, moment: datetime) -> JsonObject:
    from security_lakehouse.ccf_evaluation import evaluate_safeguards

    if all(pinned_path(lake / relative).is_file() for relative in (_EVENTS, *_CATALOGS)):
        safeguards, controls = (read_json(lake / relative, base_dir=lake) for relative in _CATALOGS)
        assessment = evaluate_safeguards(
            read_jsonl(lake / _EVENTS, base_dir=lake),
            safeguards,
            {str(row["control_id"]): row for row in controls["controls"]},
            now=moment,
        )
    else:
        assessment = _withhold_passes(read_json(lake / _ASSESSMENT, base_dir=lake))
    return {**assessment, "reevaluated_at": utc_iso(moment)}


def _withhold_passes(assessment: JsonObject) -> JsonObject:
    """A lake without its frozen catalogs cannot be judged again, so its old passes no longer count."""

    def withhold(row: dict[str, Any]) -> dict[str, Any]:
        if row.get("status") != ControlVerdict.PASS:
            return row
        reasons = {"reasons": [*row["reasons"], _WITHHELD_REASON]} if "reasons" in row else {}
        return {**row, "status": ControlVerdict.NOT_EVALUATED.value, **reasons}

    parts = ("safeguards", "asset_results", "requirements")
    return {**assessment, **{part: [withhold(row) for row in assessment.get(part) or []] for part in parts}}
