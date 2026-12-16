"""Offline deployment settings stay distinct from control conclusions."""

import json

import pytest

from security_lakehouse import api_v1
from security_lakehouse.cli import main
from security_lakehouse.investigation_graph import _id, investigation_graph
from security_lakehouse.io import read_jsonl
from security_lakehouse.pipeline import run_pipeline

REPORT = {
    "account": "team1",
    "cluster": "east",
    "deployment": "chat",
    "model": "example-v1",
    "host": "node1",
    "container": "pod1",
    "artifact_sha256": "a" * 64,
    "observed_at": "2026-01-01T00:00:00Z",
    "source_ref": "snapshot-123",
    "authentication_required": True,
    "access_restricted": False,
    "public_endpoint": True,
    "tls_required": None,
    "synthetic": True,
}


def convert(tmp_path, report):
    source, target = tmp_path / "config.json", tmp_path / "raw.jsonl"
    source.write_text(json.dumps(report))
    assert (
        main(["ingestion", "import-model-config", "--report", str(source), "--tenant-id", "work", "--out", str(target)])
        == 0
    )
    return target


def test_config_pipeline(tmp_path):
    raw = convert(tmp_path, REPORT)
    lake = tmp_path / "lake"
    run_pipeline(raw, lake, tenant_id="work")
    rows = read_jsonl(lake / "silver/normalized_events.jsonl")
    assert {row["event_type"]: row["status"] for row in rows} == {
        "model.authentication_required": "pass",
        "model.access_restricted": "open",
        "model.public_endpoint": "open",
        "model.tls_required": "not_evaluated",
    }
    assert all(r["event_time"] == REPORT["observed_at"] and "snapshot-123" in r["evidence_ref"] for r in rows)
    assert all(not r["control_ids"] and not r["safeguard_ids"] for r in rows)
    assert read_jsonl(raw)[0]["attributes"]["artifact_sha256"] == "a" * 64
    code, body = api_v1.handle_get("/api/v1/evidence", {}, lake)
    assert code == 200 and len(body["data"]) == 4
    graph = investigation_graph(lake, root=_id("asset", "work", rows[0]["asset_id"]), depth=3)
    assert {"cluster: east", "host: node1", "container: pod1", "model: example-v1"} <= {
        n["label"] for n in graph["nodes"]
    }
    labels = {n["id"]: n["label"] for n in graph["nodes"]}
    deployment = rows[0]["asset_id"]
    assert {
        (labels[e["source"]], labels[e["target"]])
        for e in graph["edges"]
        if e["kind"] == "contains"
        and (e["source"].startswith("model_context:") or e["target"].startswith("model_context:"))
    } == {
        ("cluster: east", deployment),
        ("host: node1", deployment),
        (deployment, "container: pod1"),
        (deployment, "model: example-v1"),
    }


def test_mcp_config_evidence(tmp_path):
    pytest.importorskip("mcp")
    from security_lakehouse.mcp_server import build_server
    from test_mcp_server import call_tool

    lake = tmp_path / "lake"
    run_pipeline(convert(tmp_path, REPORT), lake, tenant_id="work")
    assert len(call_tool(build_server(lake), "list_evidence")) == 4


@pytest.mark.parametrize("value", [None, "false", 0, {}, []])
def test_unreadable_settings_never_pass(tmp_path, value):
    report = {
        k: v for k, v in REPORT.items() if k not in ("authentication_required", "access_restricted", "public_endpoint")
    }
    rows = read_jsonl(convert(tmp_path, dict(report, tls_required=value)))
    assert {r["status"] for r in rows} == {"not_evaluated"}


@pytest.mark.parametrize(
    "change",
    [
        {"artifact_sha256": "bad"},
        {"account": ""},
        {"observed_at": "2999-01-01T00:00:00Z"},
        {"token": "fixture-secret"},
        {"tenant_id": "other"},
    ],
)
def test_invalid_report_never_published(tmp_path, change):
    with pytest.raises(SystemExit) as exc:
        convert(tmp_path, dict(REPORT, **change))
    assert "fixture-secret" not in str(exc.value)
    assert not (tmp_path / "raw.jsonl").exists()


def test_explicit_settings_and_publication(tmp_path):
    report = dict(REPORT, access_restricted=True, public_endpoint=False, tls_required=True)
    raw = convert(tmp_path, report)
    assert {r["status"] for r in read_jsonl(raw)} == {"pass"}
    before = raw.read_bytes()
    with pytest.raises(SystemExit):
        convert(tmp_path, REPORT)
    assert raw.read_bytes() == before and raw.stat().st_mode & 0o777 == 0o600


def test_snapshot_size_limit(tmp_path):
    with pytest.raises(SystemExit):
        convert(tmp_path, dict(REPORT, tls_required="x" * 65536))
    assert not (tmp_path / "raw.jsonl").exists()
