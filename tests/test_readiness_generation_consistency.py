"""Readiness uses one evaluation and bounded control-test aggregation."""

import tracemalloc

from security_lakehouse import audit_readiness
from security_lakehouse.generations import ARTIFACTS, new_generation, publish_generation, seal_generation
from security_lakehouse.io import read_jsonl, write_jsonl
from test_api_v1 import _seed_lake
from test_audit_readiness import _readiness


def test_readiness_does_not_mix_control_test_generations(tmp_path, monkeypatch):
    first, second = new_generation(tmp_path), new_generation(tmp_path)
    for generation, result in ((first, "fail"), (second, "pass")):
        _seed_lake(generation)
        tests_path = generation / "gold/control_tests.jsonl"
        rows = read_jsonl(tests_path)
        for row in rows:
            row["result"] = result
        write_jsonl(tests_path, rows)
        for path in generation.rglob("*"):
            if path.is_file() and path.relative_to(generation).as_posix() not in ARTIFACTS:
                path.unlink()
        seal_generation(generation, legacy=True)
    publish_generation(tmp_path, first)
    original = audit_readiness.build_current_posture

    def interleaved(*args, **kwargs):
        posture = original(*args, **kwargs)
        publish_generation(tmp_path, second)
        return posture

    monkeypatch.setattr(audit_readiness, "build_current_posture", interleaved)
    data = _readiness(tmp_path, "generation-check")
    assert data["control_tests"] == {"passing": 0, "failing": 2, "total": 2}


def test_control_test_summary_does_not_retain_payloads(tmp_path):
    write_jsonl(
        tmp_path / "gold/control_tests.jsonl",
        ({"result": "pass" if i % 2 else "fail", "details": "x" * 65536} for i in range(128)),
    )
    tracemalloc.start()
    try:
        counts = audit_readiness._control_test_counts(tmp_path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert counts == {"passing": 64, "failing": 64, "total": 128}
    assert peak < 2 * 1024 * 1024


def test_snapshot_metadata_has_verified_hash_without_payload(tmp_path):
    import json

    from security_lakehouse import assessment
    from test_snapshot_read_performance import history

    paths, _ = history(tmp_path)
    rows = assessment._iter_snapshots(tmp_path, metadata_only=True)
    assert len(rows) == len(paths)
    for _, payload, path in rows:
        assert payload == {key: json.loads(path.read_text())[key] for key in ("evaluated_at", "assessment_hash")}


def test_readiness_snapshot_summary_still_rejects_old_tampering(tmp_path):
    import json

    import pytest

    from security_lakehouse import assessment
    from test_snapshot_read_performance import history

    paths, _ = history(tmp_path)
    latest = json.loads(paths[-1].read_text())
    data = _readiness(tmp_path, "history-summary")
    assert data["snapshots"] == {
        "count": len(paths),
        "latest_hash": latest["assessment_hash"],
        "latest_at": latest["evaluated_at"],
    }
    paths[0].write_text("{}")
    with pytest.raises(assessment.SnapshotIntegrityError):
        _readiness(tmp_path, "tampered-history")
