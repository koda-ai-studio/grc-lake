"""A table larger than one sync is read to the end over later syncs, and passes only then."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from security_lakehouse.connector_runner import run_connector_sync
from security_lakehouse.connector_state import append_config_event
from security_lakehouse.ingestion.watermark import read_mapping_cursors
from security_lakehouse.io import read_jsonl

TEMPLATE = json.loads((Path(__file__).parent / "fixtures/ocsf/ocsf_identity_events.json").read_text())[0]
START = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=20)
CONNECTORS = [
    "databricks-evidence-lake",
    "snowflake-evidence-lake",
    "clickhouse-telemetry-lake",
    "bigquery-evidence-lake",
    "postgres-evidence-db",
    "iceberg-parquet-lake",
]


def _row(index: int, *, minutes: float | None = None, mfa: bool = True, **changes: Any) -> dict[str, Any]:
    row = deepcopy(TEMPLATE)
    row["metadata"]["uid"] = f"event-{index}"
    row["user"]["uid"] = f"user-{index}"
    at = START + timedelta(minutes=index * 10 if minutes is None else minutes)
    row["time_dt"] = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    row["is_mfa"] = mfa
    return {**row, **changes}


class Lake:
    def __init__(self, root: Path, connector: str = "postgres-evidence-db", *, limit: int = 3, tables=("events",)):
        self.path, self.connector, self.fixtures = root / "lake", connector, root / "fixtures"
        self.fixtures.mkdir()
        self.configure(limit, tables)

    def configure(self, limit: int, tables=("events",)) -> None:
        mappings = [{"preset": "ocsf/authentication", "name": t, "source": {"table": t}} for t in tables]
        append_config_event(
            self.path,
            connector_id=self.connector,
            state="enabled",
            actor="test",
            credentials={"host": "dbc-a1b2345c-d6e7.cloud.databricks.com"},
            options={"mappings": mappings, "max_rows_per_sync": limit},
        )

    def write(self, rows: list[dict[str, Any]], table: str = "events") -> None:
        (self.fixtures / f"{table}.json").write_text(json.dumps(rows))

    def sync(self) -> Any:
        return run_connector_sync(self.path, connector_id=self.connector, fixture_dir=self.fixtures, materialize=False)

    def raw(self) -> list[dict[str, Any]]:
        return read_jsonl(self.path / "raw/connector_events.jsonl")

    def evidence(self) -> dict[str, str]:
        return {
            row["attributes"]["source_id"][0]: row["status"]
            for row in self.raw()
            if not row["attributes"].get("collection_gap")
        }

    def gaps(self) -> list[str]:
        return [row["attributes"]["reason"] for row in self.raw() if row["attributes"].get("collection_gap")]


@pytest.mark.parametrize("connector", CONNECTORS)
def test_a_table_over_the_limit_is_read_to_the_end(tmp_path: Path, connector: str) -> None:
    lake = Lake(tmp_path, connector)
    rows = [_row(i, mfa=i != 6) for i in range(8)]
    lake.write(rows[::-1])

    first = lake.sync()
    assert first.run["metadata"]["partial"] is True
    assert set(lake.evidence().values()) == {"not_evaluated"}
    assert len(lake.evidence()) == 3

    second = lake.sync()
    assert second.run["metadata"]["partial"] is True
    assert "pass" not in lake.evidence().values()

    while (result := lake.sync()).coverage_gaps:
        pass
    assert lake.evidence() == {f"event-{i}": "open" if i == 6 else "pass" for i in range(8)}
    assert lake.gaps() == []
    assert result.watermark_cursor == rows[-1]["time_dt"]
    assert not any("mapping_original_status" in row["attributes"] for row in lake.raw())
    assert not any("mapping_partial" in row["attributes"] for row in lake.raw())


def test_rows_sharing_one_time_at_the_boundary_are_all_read(tmp_path: Path) -> None:
    lake = Lake(tmp_path)
    lake.write([_row(0), _row(1), _row(2, minutes=30), _row(3, minutes=30), _row(4, minutes=30), _row(5, minutes=40)])
    for _ in range(4):
        lake.sync()
    assert set(lake.evidence()) == {f"event-{i}" for i in range(6)}
    assert set(lake.evidence().values()) == {"pass"}


def test_more_rows_at_one_time_than_the_limit_stay_a_gap(tmp_path: Path) -> None:
    lake = Lake(tmp_path)
    lake.write([_row(i, minutes=5) for i in range(4)])
    for _ in range(3):
        result = lake.sync()
        [gap] = result.coverage_gaps
        assert gap["reason"] == "row_limit_exceeded"
        assert "max_rows_per_sync" in gap["message"]
        assert "pass" not in lake.evidence().values()
    lake.configure(4)
    assert lake.sync().coverage_gaps == []
    assert set(lake.evidence().values()) == {"pass"}


def test_a_small_table_keeps_its_place_while_a_large_one_catches_up(tmp_path: Path) -> None:
    lake = Lake(tmp_path, tables=("events", "small"))
    lake.write([_row(i) for i in range(8)])
    lake.write([_row(100, minutes=0), _row(101, minutes=5)], "small")
    lake.sync()
    assert {k: v for k, v in lake.evidence().items() if k.startswith("event-10")} == {
        "event-100": "pass",
        "event-101": "pass",
    }
    # Older than the large table's newest row, but newer than anything read from this table.
    lake.write([_row(100, minutes=0), _row(101, minutes=5), _row(102, minutes=6)], "small")
    while lake.sync().coverage_gaps:
        pass
    assert set(lake.evidence().values()) == {"pass"}
    assert "event-102" in lake.evidence()


def test_a_slower_table_is_not_skipped_by_a_faster_one(tmp_path: Path) -> None:
    lake = Lake(tmp_path, limit=50, tables=("events", "slow"))
    lake.write([_row(0), _row(1, minutes=600)])
    lake.write([_row(100, minutes=0)], "slow")
    lake.sync()
    lake.write([_row(100, minutes=0), _row(101, minutes=300)], "slow")
    lake.sync()
    assert "event-101" in lake.evidence()


@pytest.mark.parametrize("position", [1, 7])
def test_an_unreadable_row_holds_every_pass_until_it_is_repaired(tmp_path: Path, position: int) -> None:
    lake = Lake(tmp_path)
    rows = [_row(i) for i in range(8)]
    rows[position]["user"] = {}
    lake.write(rows)
    for _ in range(6):
        result = lake.sync()
        assert result.run["metadata"]["partial"] is True
        assert "pass" not in lake.evidence().values()
    assert len(lake.evidence()) == 7
    assert "unmappable_rows" in lake.gaps()
    [gap] = [row for row in lake.raw() if row["attributes"].get("reason") == "unmappable_rows"]
    assert gap["attributes"]["unmapped_rows"] == 1

    lake.write([_row(i) for i in range(8)])
    assert any(not lake.sync().coverage_gaps for _ in range(8))
    assert lake.gaps() == []
    assert lake.evidence() == {f"event-{i}": "pass" for i in range(8)}


def test_a_page_of_unreadable_rows_does_not_stop_the_other_tables(tmp_path: Path) -> None:
    lake = Lake(tmp_path, tables=("events", "small"))
    rows = [_row(i) for i in range(7)]
    rows[6]["user"] = {}
    lake.write(rows)
    lake.write([_row(100)], "small")
    for _ in range(4):
        lake.sync()
    lake.write([_row(100), _row(101, minutes=1100, mfa=False)], "small")
    for _ in range(3):
        assert lake.sync().run["metadata"]["partial"] is True
    assert lake.evidence()["event-101"] == "open"
    assert "unmappable_rows" in lake.gaps()
    assert "pass" not in {status for uid, status in lake.evidence().items() if not uid.startswith("event-10")}


def test_a_table_that_starts_empty_is_read_from_its_beginning(tmp_path: Path) -> None:
    lake = Lake(tmp_path, limit=50, tables=("events", "slow"))
    lake.write([_row(0), _row(1, minutes=600)])
    lake.write([], "slow")
    lake.sync()
    lake.write([_row(100, minutes=60, mfa=False)], "slow")
    lake.sync()
    assert lake.evidence()["event-100"] == "open"


@pytest.mark.parametrize("limit", [2, 50])
def test_a_row_dated_in_the_future_does_not_stop_collection(tmp_path: Path, limit: int) -> None:
    lake = Lake(tmp_path, limit=limit)
    rows = [_row(0), _row(1), _row(2), {**_row(3), "time_dt": "2099-01-01T00:00:00Z"}]
    lake.write(rows)
    for _ in range(4):
        lake.sync()
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    lake.write([*rows, {**_row(4, mfa=False), "time_dt": now}])
    for _ in range(4):
        lake.sync()
    assert lake.evidence()["event-4"] == "open"


def test_a_row_without_a_time_is_reported_while_catching_up(tmp_path: Path) -> None:
    """Databases that sort empty times last would otherwise never return the row."""
    from security_lakehouse.lake_mapping import MappingProgress, collect_mapped_evidence, resolve_mapping_ref, track

    rows = [*[_row(i) for i in range(4)], _row(9, time_dt=None)]
    spec = resolve_mapping_ref({"preset": "ocsf/authentication", "source": {"table": "events"}})

    def nulls_last(read, since, limit):
        if any(item.op == "is_null" and item.column == "time_dt" for item in read.filters):
            return [rows[-1]][:limit]
        return [row for row in rows if since is None or (row["time_dt"] and row["time_dt"] >= since)][:limit]

    progress = MappingProgress("scope", {})
    for _ in range(4):
        with track(progress):
            events = collect_mapped_evidence(nulls_last, [spec], max_rows=2)
        assert "unmappable_rows" in {row["attributes"].get("reason") for row in events}
        assert "pass" not in {row["status"] for row in events}
    assert progress.completed == set()


def test_a_reader_that_returns_unordered_rows_does_not_move_on() -> None:
    from security_lakehouse.lake_mapping import MappingProgress, collect_mapped_evidence, resolve_mapping_ref, track

    rows = [_row(5), _row(0), _row(7)]
    spec = resolve_mapping_ref({"preset": "ocsf/authentication", "source": {"table": "events"}})
    progress = MappingProgress("scope", {})
    with track(progress):
        events = collect_mapped_evidence(lambda *args: rows, [spec], max_rows=2)
    assert progress.cursors == {}
    assert [row["attributes"]["reason"] for row in events if row["attributes"].get("collection_gap")] == [
        "row_limit_exceeded"
    ]


def test_changing_the_mapping_starts_over_and_never_releases_the_old_scope(tmp_path: Path) -> None:
    lake = Lake(tmp_path)
    lake.write([_row(i) for i in range(8)])
    lake.sync()
    lake.write([_row(i) for i in range(50, 52)])
    lake.configure(10)
    assert lake.sync().coverage_gaps == []
    evidence = lake.evidence()
    assert {evidence["event-50"], evidence["event-51"]} == {"pass"}
    assert {evidence[f"event-{i}"] for i in range(3)} == {"not_evaluated"}


def test_late_rows_within_the_lookback_are_read_after_catching_up(tmp_path: Path) -> None:
    """The lookback promise holds even when the row lands behind the resume point."""
    lake = Lake(tmp_path)
    now_minutes = (datetime.now(UTC) - START).total_seconds() / 60
    rows = [_row(i, minutes=now_minutes - 40 + i) for i in range(6)]
    lake.write(rows)
    lake.sync()
    late = _row(90, minutes=now_minutes - 45)
    lake.write([late, *rows])
    for _ in range(8):
        lake.sync()
    assert "event-90" in lake.evidence()


def test_positions_are_kept_per_mapping_and_scope(tmp_path: Path) -> None:
    lake = Lake(tmp_path)
    lake.write([_row(i) for i in range(8)])
    result = lake.sync()
    scope = result.run["metadata"]["watermark_scope_id"]
    cursor = read_mapping_cursors(lake.path, lake.connector, scope_id=scope)["events"]
    assert cursor["position"] == _row(3)["time_dt"]
    assert cursor["catching_up"] is True
    assert read_mapping_cursors(lake.path, lake.connector, scope_id="other") == {}
    assert result.watermark_cursor is None
