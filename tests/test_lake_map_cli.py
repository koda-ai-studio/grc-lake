"""``grc-lake lake map --dry-run`` and ``lake presets``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from security_lakehouse import cli
from security_lakehouse.connector_runner import CONNECTOR_RAW_FILE
from security_lakehouse.connector_state import append_config_event
from security_lakehouse.ingestion.watermark import read_watermark

OCSF = Path(__file__).parent / "fixtures" / "ocsf"


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict]:
    code = cli.main(list(argv))
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else {}


def _spec_file(tmp_path: Path, **overrides: object) -> Path:
    spec = {
        "spec_version": 1,
        "name": "ct_api",
        "source": {"table": "db.cloud_trail_mgmt_2_0"},
        "filters": [{"column": "class_uid", "op": "eq", "value": 6003}],
        "fields": {
            "id": {"column": "metadata.uid"},
            "observed_at": {"column": "time", "format": "epoch_ms"},
            "asset_id": {"column": "resources[0].uid"},
        },
    }
    spec.update(overrides)
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def test_dry_run_previews_mapped_rows_and_compiled_sql(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, report = _run(
        capsys,
        "lake",
        "map",
        "--mapping",
        str(_spec_file(tmp_path)),
        "--input",
        str(OCSF / "cloud_trail_mgmt_2_0.json"),
        "--dialect",
        "databricks",
        "--dry-run",
    )
    assert code == 0
    assert report["valid"] is True
    assert report["dry_run"] is True
    assert report["rows_read"] == 3
    assert report["mapped_count"] == 1
    assert report["filtered"] == 2
    assert report["errors"] == []
    [event] = report["preview"]
    assert event["entity"]["asset_id"] == "arn:aws:s3:::acme-audit-logs"
    assert report["query"]["dialect"] == "databricks"
    assert report["query"]["sql"].startswith("SELECT ")
    assert report["query"]["params"] == {"p0": 6003}


def test_dry_run_with_a_preset_and_limit(capsys: pytest.CaptureFixture[str]) -> None:
    code, report = _run(
        capsys,
        "lake",
        "map",
        "--preset",
        "ocsf/compliance_finding",
        "--table",
        "sec.sh_findings_2_0",
        "--input",
        str(OCSF / "sh_findings_2_0.json"),
        "--limit",
        "1",
        "--dry-run",
    )
    assert code == 0
    assert report["mapping"] == "ocsf_compliance_finding"
    assert report["mapped_count"] == 2
    assert len(report["preview"]) == 1


def test_row_errors_exit_2_with_row_numbers(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = tmp_path / "rows.jsonl"
    rows.write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {"metadata": {"uid": "a"}, "time": 1, "class_uid": 6003, "resources": [{"uid": "r"}]},
                {"metadata": {"uid": "b"}, "time": "later", "class_uid": 6003, "resources": [{"uid": "r"}]},
            ]
        ),
        encoding="utf-8",
    )
    code, report = _run(
        capsys, "lake", "map", "--mapping", str(_spec_file(tmp_path)), "--input", str(rows), "--dry-run"
    )
    assert code == 2
    assert report["mapped_count"] == 1
    assert report["errors"] == [{"row": 2, "error": "fields.observed_at: cannot read time='later' as epoch_ms"}]


def test_invalid_spec_exits_1_with_every_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _spec_file(tmp_path, spec_version=3, name="Bad Name")
    code, report = _run(capsys, "lake", "map", "--mapping", str(path), "--dry-run")
    assert code == 1
    assert report["valid"] is False
    assert any(e.startswith("spec_version") for e in report["errors"])
    assert any(e.startswith("name") for e in report["errors"])


def test_without_dry_run_the_command_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["lake", "map", "--mapping", str(_spec_file(tmp_path))])
    assert code == 1
    assert "--dry-run" in capsys.readouterr().err


def test_parquet_input_is_read_when_pyarrow_is_installed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    rows = json.loads((OCSF / "cloud_trail_mgmt_2_0.json").read_text(encoding="utf-8"))
    path = tmp_path / "rows.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [{k: r[k] for k in ("metadata", "time", "class_uid")} | {"resources": r.get("resources", [])} for r in rows]
        ),
        path,
    )
    code, report = _run(
        capsys, "lake", "map", "--mapping", str(_spec_file(tmp_path)), "--input", str(path), "--dry-run"
    )
    assert code == 0, report
    assert report["mapped_count"] == 1


def test_connector_preview_reads_through_the_configured_connector_without_writing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lake = tmp_path / "lake"
    append_config_event(
        lake,
        connector_id="clickhouse-telemetry-lake",
        state="enabled",
        actor="t",
        options={"mapping": {"preset": "ocsf/api_activity", "source": {"table": "cloud_trail_mgmt_2_0"}}},
    )
    code, report = _run(
        capsys,
        "lake",
        "map",
        "--lake",
        str(lake),
        "--connector-id",
        "clickhouse-telemetry-lake",
        "--fixture-dir",
        str(OCSF),
        "--dry-run",
    )
    assert code == 0, report
    assert report["mapped_count"] == 1
    assert report["preview"][0]["event_type"] == "ocsf.api_activity"
    assert not (lake / CONNECTOR_RAW_FILE).exists()
    assert read_watermark(lake, "clickhouse-telemetry-lake") is None


def test_presets_command_lists_the_ocsf_presets(capsys: pytest.CaptureFixture[str]) -> None:
    code, report = _run(capsys, "lake", "presets")
    assert code == 0
    names = {row["preset"] for row in report["presets"]}
    assert {"ocsf/authentication", "ocsf/security_finding"} <= names
    assert all("OCSF 1." in row["description"] for row in report["presets"])


def test_connector_preview_exits_partial_when_read_budget_hides_rows(tmp_path, capsys):
    lake = tmp_path / "lake"
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    original = json.loads((OCSF / "cloud_trail_mgmt_2_0.json").read_text())[-1]
    rows = [dict(original, metadata={"uid": f"event-{i}"}) for i in range(21)]
    (fixtures / "events.json").write_text(json.dumps(rows))
    append_config_event(
        lake,
        connector_id="clickhouse-telemetry-lake",
        state="enabled",
        actor="test",
        options={"mapping": {"preset": "ocsf/api_activity", "source": {"table": "events"}}},
    )
    code, report = _run(
        capsys,
        "lake",
        "map",
        "--lake",
        str(lake),
        "--connector-id",
        "clickhouse-telemetry-lake",
        "--fixture-dir",
        str(fixtures),
        "--limit",
        "1",
        "--dry-run",
    )
    assert code == 2
    assert report["partial"] is True
    assert report["mappings"][0]["truncated"] is True
    assert report["mapped_count"] == 20
    assert report["errors"] == []
    assert not (lake / CONNECTOR_RAW_FILE).exists()


def _ocsf_sample(tmp_path: Path, row: dict) -> Path:
    path = tmp_path / "rows.json"
    path.write_text(json.dumps([row]), encoding="utf-8")
    return path


def _ocsf_logon_row() -> dict:
    return {
        "class_uid": 3002,
        "metadata": {"uid": "login-1", "version": "1.1.0"},
        "time": 1767225600000,
        "time_dt": "2026-01-01T00:00:00Z",
        "activity_id": 1,
        "status_id": 1,
        "is_mfa": True,
        "user": {"uid": "u-1", "name": "alice@example.com"},
        "cloud": {"account": {"uid": "111122223333"}},
        "src_endpoint": {"ip": "192.0.2.10"},
    }


def test_dry_run_names_bindings_the_ccf_cannot_evaluate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, report = _run(
        capsys,
        "lake",
        "map",
        "--preset",
        "ocsf/authentication",
        "--input",
        str(_ocsf_sample(tmp_path, _ocsf_logon_row())),
        "--limit",
        "0",
        "--dry-run",
    )
    assert code == 0
    assert report["preview"] == []
    assert report["unevaluable_safeguards"] == [
        {
            "safeguard_id": "SG-IDENTITY-001",
            "event_types": ["ocsf.authentication"],
            "bound_events": 1,
            "reason": "The safeguard has no declared evidence-type contract.",
        }
    ]


def test_dry_run_reason_matches_the_published_ccf_assessment(tmp_path: Path) -> None:
    from security_lakehouse.generations import active_generation
    from security_lakehouse.lake_mapping import map_rows, resolve_mapping_ref, unevaluable_safeguards
    from security_lakehouse.pipeline import run_pipeline

    spec = resolve_mapping_ref({"preset": "ocsf/authentication", "source": {"table": "t"}})
    events = map_rows(spec, [_ocsf_logon_row()], tenant_id="t1").events
    raw = tmp_path / "raw.jsonl"
    raw.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    run_pipeline(raw, tmp_path / "lake", tenant_id="t1")
    generation = active_generation(tmp_path / "lake") or tmp_path / "lake"
    assessment = json.loads((generation / "gold" / "ccf_assessment.json").read_text(encoding="utf-8"))
    [warning] = unevaluable_safeguards(events)
    [asset] = [row for row in assessment["asset_results"] if row["safeguard_id"] == warning["safeguard_id"]]
    assert asset["status"] == "not_evaluated"
    assert (asset["safeguard_id"], asset["reasons"]) == (warning["safeguard_id"], [warning["reason"]])


def test_bindings_outside_a_declared_contract_are_reported() -> None:
    from security_lakehouse.lake_mapping import unevaluable_safeguards

    def event(event_type: str) -> dict:
        return {"event_type": event_type, "safeguard_ids": ["SG-ENDPOINTENCRYPTION-001"]}

    from security_lakehouse.safeguards import load_safeguards

    [safeguard] = [
        item for item in load_safeguards()["safeguards"] if item["safeguard_id"] == "SG-ENDPOINTENCRYPTION-001"
    ]
    accepted = safeguard["required_evidence_types"][0]
    assert unevaluable_safeguards([event(accepted)]) == []
    [warning] = unevaluable_safeguards([event(accepted), event("ocsf.device_inventory")])
    assert warning["event_types"] == ["ocsf.device_inventory"]
    assert warning["bound_events"] == 1
    assert warning["reason"] == "Bound evidence does not match the safeguard evidence types."


def test_provider_aliases_that_satisfy_a_contract_are_not_reported() -> None:
    from security_lakehouse.lake_mapping import unevaluable_safeguards

    event = {"event_type": "intune.device.encryption", "safeguard_ids": ["SG-ENDPOINTENCRYPTION-001"]}
    assert unevaluable_safeguards([event]) == []
