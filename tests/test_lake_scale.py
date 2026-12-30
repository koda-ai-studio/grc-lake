"""Incremental materialize, split schedules, and warehouse scale tier."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from security_lakehouse.connector_state import append_config_event, latest_config
from security_lakehouse.generations import active_generation
from security_lakehouse.lake_eval import run_lake_eval
from security_lakehouse.lake_scale import (
    DEFAULT_EVAL_SCHEDULE,
    apply_split_schedule_defaults,
    connector_materialize_on_sync,
    lake_eval_schedule,
    resolve_materialize_strategy,
)
from security_lakehouse.pipeline import run_pipeline, run_pipeline_incremental
from security_lakehouse.scale_synthesis import write_audit_scale_fixture
from security_lakehouse.scheduler import eval_schedule_status, tick


def test_apply_split_schedule_defaults_sets_eval_and_ingest_only() -> None:
    opts = apply_split_schedule_defaults({"sync_schedule": "every 15m"})
    assert opts["eval_schedule"] == DEFAULT_EVAL_SCHEDULE
    assert opts["split_ingest_eval"] is True
    assert opts["materialize"] is False


def test_connector_materialize_on_sync_respects_split_mode() -> None:
    assert connector_materialize_on_sync({"split_ingest_eval": True}) is False
    assert connector_materialize_on_sync({"split_ingest_eval": True, "materialize": True}) is True
    assert connector_materialize_on_sync({}) is True


def test_run_pipeline_incremental_processes_only_delta(tmp_path: Path) -> None:
    raw = tmp_path / "raw.jsonl"
    lake = tmp_path / "lake"
    write_audit_scale_fixture(raw, 40, controls_per_event=1, open_ratio=0.2, seed=11)
    run_pipeline(raw, lake)
    manifest_v1 = json.loads((lake / "manifest.json").read_text(encoding="utf-8"))
    assert manifest_v1["materialize_mode"] == "full"
    assert manifest_v1["row_counts"]["silver"] == 40

    rows = [json.loads(line) for line in raw.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows.append(
        {
            **rows[0],
            "event_id": "scale-delta-0001",
            "status": "open",
            "severity": "critical",
        }
    )
    raw.write_text("\n".join(json.dumps(row, sort_keys=True) for row in rows) + "\n", encoding="utf-8")

    result = run_pipeline_incremental(raw, lake)
    manifest_v2 = json.loads((lake / "manifest.json").read_text(encoding="utf-8"))
    assert manifest_v2["materialize_mode"] == "incremental"
    assert manifest_v2["delta_count"] == 1
    assert manifest_v2["row_counts"]["silver"] == 41
    assert result.silver_count == 41


def test_run_pipeline_incremental_noop_when_unchanged(tmp_path: Path) -> None:
    raw = tmp_path / "raw.jsonl"
    lake = tmp_path / "lake"
    write_audit_scale_fixture(raw, 25, controls_per_event=1, open_ratio=0.1, seed=3)
    run_pipeline(raw, lake)
    manifest_v1 = json.loads((lake / "manifest.json").read_text(encoding="utf-8"))

    result = run_pipeline_incremental(raw, lake)
    manifest_v2 = json.loads((lake / "manifest.json").read_text(encoding="utf-8"))
    assert result.silver_count == manifest_v1["row_counts"]["silver"]
    assert manifest_v2["row_counts"]["silver"] == manifest_v1["row_counts"]["silver"]


def test_resolve_materialize_strategy_warehouse_required_above_threshold(tmp_path: Path, monkeypatch) -> None:
    raw = tmp_path / "raw.jsonl"
    lake = tmp_path / "lake"
    write_audit_scale_fixture(raw, 120, controls_per_event=1, open_ratio=0.1, seed=4)
    run_pipeline(raw, lake)
    monkeypatch.setattr(
        "security_lakehouse.lake_scale.WAREHOUSE_ROW_THRESHOLD",
        50,
    )
    strategy = resolve_materialize_strategy(lake, raw, env={})
    assert strategy["mode"] == "warehouse_required"
    assert strategy["warehouse_sink_configured"] is False


def test_an_operator_can_raise_the_event_limit_in_server_mode(tmp_path: Path, monkeypatch) -> None:
    from security_lakehouse.execution_mode import server_execution

    lake = tmp_path / "lake"
    raw = lake / "raw/connector_events.jsonl"
    write_audit_scale_fixture(raw, 30, controls_per_event=1, open_ratio=0.1, seed=4)
    monkeypatch.setattr("security_lakehouse.lake_scale.WAREHOUSE_ROW_THRESHOLD", 10)
    with server_execution("platform-a"):
        refused = run_lake_eval(lake)
        assert refused.mode == "warehouse_required"
        assert "GRC_LAKE_EVALUATION_EVENTS" in str(refused.error)
        monkeypatch.setenv("GRC_LAKE_EVALUATION_EVENTS", "31")
        accepted = run_lake_eval(lake)
    assert accepted.result == "ok" and accepted.mode == "local_full"
    assert accepted.strategy["warehouse_row_threshold"] == 31


@pytest.mark.parametrize("value", ["", "many", "0", "-5", "10000001"])
def test_an_invalid_event_limit_keeps_the_default(tmp_path: Path, monkeypatch, value: str) -> None:
    raw = tmp_path / "raw.jsonl"
    write_audit_scale_fixture(raw, 12, controls_per_event=1, open_ratio=0.1, seed=4)
    monkeypatch.setattr("security_lakehouse.lake_scale.WAREHOUSE_ROW_THRESHOLD", 10)
    monkeypatch.setenv("GRC_LAKE_EVALUATION_EVENTS", value)
    strategy = resolve_materialize_strategy(tmp_path / "lake", raw, env={})
    assert strategy["mode"] == "warehouse_required"
    assert strategy["warehouse_row_threshold"] == 10


def test_a_run_does_not_load_its_own_evidence_twice(tmp_path: Path, monkeypatch) -> None:
    """The posture step reuses the rows in memory and writes what a fresh read would."""
    from security_lakehouse import assessment

    raw = tmp_path / "raw.jsonl"
    lake = tmp_path / "lake"
    write_audit_scale_fixture(raw, 60, controls_per_event=2, open_ratio=0.3, seed=5)
    now = datetime.now(UTC)
    monkeypatch.setattr(assessment, "_utcnow", lambda: now)
    read = assessment.read_jsonl
    loaded: list[str] = []
    monkeypatch.setattr(assessment, "read_jsonl", lambda path, **kw: loaded.append(Path(path).name) or read(path, **kw))
    run_pipeline(raw, lake)
    assert loaded == []

    written = json.loads((lake / "gold/current_posture.json").read_text(encoding="utf-8"))
    generation = active_generation(lake)
    assert generation is not None
    reread = assessment.build_current_posture(generation, now=now)
    # Sealing the generation after the write adds its identity to later reads.
    for sealed in ("generation", "assessment_hash"):
        reread.pop(sealed, None)
        written.pop(sealed, None)
    assert written == reread
    assert "normalized_events.jsonl" in loaded


def test_configure_applies_split_schedule_defaults(tmp_path: Path) -> None:
    append_config_event(
        tmp_path,
        connector_id="github-security",
        state="enabled",
        actor="alice",
        credentials={"credential_ref": "GRC_LAKE_GITHUB_APP_INSTALLATION_TOKEN"},
        options={"sync_schedule": "every 15m", "repo": "acme/app"},
    )
    config = latest_config(tmp_path, "github-security")
    opts = config["options"]
    assert opts["eval_schedule"] == DEFAULT_EVAL_SCHEDULE
    assert opts["split_ingest_eval"] is True
    assert opts["materialize"] is False


def test_scheduler_fires_split_sync_and_lake_eval(tmp_path: Path) -> None:
    append_config_event(
        tmp_path,
        connector_id="github-security",
        state="enabled",
        actor="alice",
        options={
            "sync_schedule": "every 5m",
            "eval_schedule": "every 10m",
            "repo": "acme/model-service",
            "fixture_dir": str(Path(__file__).parent / "fixtures" / "github-governance"),
        },
    )
    base = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    sync_calls: list[bool] = []

    def connector_runner(_lake, **kwargs):
        sync_calls.append(kwargs.get("materialize", True))
        return {"result": "ok", "evidence_count": 5}

    first = tick(tmp_path, now=base, connector_runner=connector_runner)
    assert any(row.get("target_kind") == "connector" for row in first)
    assert sync_calls == [False]

    second = tick(tmp_path, now=base + timedelta(minutes=10), connector_runner=connector_runner)
    kinds = [row.get("target_kind") for row in second]
    assert "lake_eval" in kinds


def test_lake_eval_schedule_from_enabled_connector(tmp_path: Path) -> None:
    append_config_event(
        tmp_path,
        connector_id="github-security",
        state="enabled",
        actor="alice",
        options={"sync_schedule": "every 15m"},
    )
    assert lake_eval_schedule(tmp_path) == DEFAULT_EVAL_SCHEDULE


def test_eval_schedule_status_marks_never_fired_as_overdue(tmp_path: Path) -> None:
    append_config_event(
        tmp_path,
        connector_id="github-security",
        state="enabled",
        actor="alice",
        options={"sync_schedule": "every 15m", "eval_schedule": "every 6h"},
    )
    status = eval_schedule_status(tmp_path)
    assert status["last_fired_at"] is None
    assert status["next_eval_at"] is not None
    assert status["eval_overdue"] is True


def test_eval_schedule_status_tracks_next_due_after_tick(tmp_path: Path) -> None:
    append_config_event(
        tmp_path,
        connector_id="github-security",
        state="enabled",
        actor="alice",
        options={
            "sync_schedule": "every 5m",
            "eval_schedule": "every 1h",
            "repo": "acme/model-service",
            "fixture_dir": str(Path(__file__).parent / "fixtures" / "github-governance"),
        },
    )
    base = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    tick(tmp_path, now=base)
    status = eval_schedule_status(tmp_path, now=base)
    assert status["last_fired_at"] is not None
    assert status["eval_overdue"] is False
    assert status["next_eval_at"] is not None


def test_run_lake_eval_writes_scale_state(tmp_path: Path) -> None:
    lake = tmp_path / "lake"
    lake.mkdir(parents=True)
    (lake / "raw").mkdir(parents=True)
    write_audit_scale_fixture(lake / "raw" / "connector_events.jsonl", 30, controls_per_event=1, open_ratio=0.1, seed=9)
    result = run_lake_eval(lake, actor="test")
    assert result.result == "ok"
    assert (lake / "gold" / "lake_scale.json").is_file()


def test_failed_export_reports_committed_local_generation(tmp_path, monkeypatch):
    from security_lakehouse.generations import active_generation

    lake = tmp_path / "lake"
    raw = lake / "raw/connector_events.jsonl"
    write_audit_scale_fixture(raw, 2, controls_per_event=1)
    monkeypatch.setattr("security_lakehouse.lake_scale.WAREHOUSE_ROW_THRESHOLD", 1)
    monkeypatch.setattr("security_lakehouse.lake_scale.warehouse_sink_configured", lambda env: True)
    exported_paths = []

    def unavailable(path, env):
        exported_paths.append(Path(path))
        raise RuntimeError("private destination failure")

    monkeypatch.setattr("security_lakehouse.lake_eval.land_if_configured", unavailable)
    result = run_lake_eval(lake, env={})
    assert result.result == "error"
    assert result.local_result == "ok"
    assert result.export_result == "error"
    assert result.pipeline is not None
    assert exported_paths == [active_generation(lake)]
    assert "private destination" not in result.error


def test_explicit_empty_sink_environment_does_not_use_process_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("GRC_LAKE_DUCKDB_PATH", str(tmp_path / "ambient.duckdb"))
    from security_lakehouse.lake_scale import warehouse_sink_configured

    assert warehouse_sink_configured({}) is False
