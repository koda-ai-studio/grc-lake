"""Finding exports retain one generation and bounded lookup memory."""

import json
import tracemalloc

from security_lakehouse import assessment, finding_exports
from security_lakehouse.generations import ARTIFACTS, new_generation, publish_generation, seal_generation
from security_lakehouse.io import read_jsonl, write_jsonl
from test_api_v1 import _seed_lake


def test_export_does_not_mix_generations(tmp_path, monkeypatch):
    lake = tmp_path / "lake"
    first, second = new_generation(lake), new_generation(lake)
    for generation, framework in ((first, "Original framework"), (second, "New framework")):
        _seed_lake(generation)
        path = generation / "gold/control_posture.jsonl"
        rows = read_jsonl(path)
        for row in rows:
            row["framework"] = framework
        write_jsonl(path, rows)
        for path in generation.rglob("*"):
            if path.is_file() and path.relative_to(generation).as_posix() not in ARTIFACTS:
                path.unlink()
        seal_generation(generation, legacy=True)
    publish_generation(lake, first)
    original = assessment.build_current_posture

    def interleaved(*args, **kwargs):
        posture = original(*args, **kwargs)
        publish_generation(lake, second)
        return posture

    monkeypatch.setattr(assessment, "build_current_posture", interleaved)
    export = finding_exports.prepare_export(lake, tenant_id="local", fmt="jsonl", limit=10)
    rows = [json.loads(line) for line in export.chunks]
    assert rows
    assert all(row["framework_ids"] == ["Original framework"] for row in rows)


def test_framework_lookup_streams_large_duplicate_rows(tmp_path):
    write_jsonl(
        tmp_path / "gold/control_posture.jsonl",
        ({"control_id": "C-1", "framework": "Example", "details": "x" * 65536} for _ in range(128)),
    )
    tracemalloc.start()
    try:
        lookup = finding_exports.frameworks_by_control(tmp_path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert lookup == {"C-1": ["Example"]}
    assert peak < 2 * 1024 * 1024


def test_framework_lookup_keeps_only_exported_controls(tmp_path):
    write_jsonl(
        tmp_path / "gold/control_posture.jsonl", [{"control_id": f"C-{i}", "framework": "Example"} for i in range(100)]
    )
    assert finding_exports.frameworks_by_control(tmp_path, control_ids={"C-2"}) == {"C-2": ["Example"]}
