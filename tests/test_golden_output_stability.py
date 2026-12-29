"""Byte-level stability of the golden pipeline's clock-independent artifacts.

These artifacts do not embed wall-clock time or lake paths. Whether evidence is
still valid depends on the evaluation time, so the run uses a fixed one. Their
bytes are then a pure function of the golden fixture, the shipped catalog, and
evaluation logic. Refactors must leave them unchanged. When an evaluation or catalog
change is intended, regenerate the digests with ``--write``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from security_lakehouse.assessment import verify_snapshot_chain, write_assessment_snapshot
from security_lakehouse.fixtures import find_fixture
from security_lakehouse.golden_fixture import GOLDEN_COMPANY
from security_lakehouse.pipeline import run_pipeline

EVALUATED_AT = datetime(2026, 12, 29, 12, tzinfo=UTC)

EXPECTED_SHA256 = {
    "gold/asset_risk.jsonl": "227a75dbcdf5d973c61784123559f5cc91bad84146991a28ad8d845987b23717",
    "gold/ccf_assessment.json": "683364f13b480652d6daa255555a108d08bb805256fe11b8710ee191f5280242",
    "gold/control_posture.jsonl": "6e99710783f105c97c6e81fbf01eadfb8a0255a808ae03483b0db58affa495e6",
    "gold/metrics.json": "a8cfe90aabf7d989255ce40e43bfdd9c3c6fd160f1e40ec6f75de3a7f5e10c6f",
    "silver/normalized_events.jsonl": "b11ed7005eb4ad6baf2e6f331499ab50cfd119429d6dc8d6d2549d0d4cdea95a",
}


def _run_at_fixed_time(raw_path: Path, lake: Path) -> None:
    with patch("security_lakehouse.pipeline.datetime", wraps=datetime) as clock:
        clock.now.return_value = EVALUATED_AT
        run_pipeline(raw_path, lake)


def test_golden_pipeline_artifacts_are_byte_identical(tmp_path: Path) -> None:
    fixture = find_fixture(GOLDEN_COMPANY)
    assert fixture is not None
    lake = tmp_path / "lake"
    _run_at_fixed_time(fixture.raw_path, lake)

    actual = {rel: hashlib.sha256((lake / rel).read_bytes()).hexdigest() for rel in EXPECTED_SHA256}
    assert actual == EXPECTED_SHA256, json.dumps(actual, indent=2, sort_keys=True)

    # Reviewed mappings still require operational evidence before they can pass.
    assessment = json.loads((lake / "gold/ccf_assessment.json").read_text())
    requirements = {row["control_id"]: row for row in assessment["requirements"]}
    for control_id in ("KSI-IAM-AAM", "KSI-IAM-APM"):
        assert requirements[control_id]["status"] == "not_evaluated"
        assert requirements[control_id]["pending_mapping_count"] == 1
        assert requirements[control_id]["reviewed_safeguard_ids"] == []
    for control_id in (
        "NIST-800-171R3-03.09.01",
        "NIST-800-171R3-03.12.05",
        "NIST-CSF-ID.IM-01",
        "NIST-CSF-ID.IM-03",
        "NIST-CSF-RS.MA-05",
        "NIST-CSF-RC.RP-04",
        "NIST-CSF-RC.RP-06",
    ):
        assert requirements[control_id]["status"] == "not_evaluated"
        assert requirements[control_id]["pending_mapping_count"] == 0

    # Round-two catalog corrections retain context without granting coverage.
    pci = requirements["PCI-DSS-8"]
    assert pci["status"] == "unmapped"
    assert pci["pending_mapping_count"] == 0
    assert pci["contextual_mappings"] == [
        {"review_state": "proposed", "role": "supporting", "safeguard_id": "SG-IDENTITY-001"}
    ]
    gdpr = requirements["GDPR-Art.33"]
    assert gdpr["reviewed_safeguard_ids"] == []
    assert gdpr["pending_mapping_count"] == 1
    assert gdpr["contextual_mappings"] == [
        {
            "review_state": "proposed",
            "role": "supporting",
            "safeguard_id": "SG-INCIDENTRESPONSE-001",
        }
    ]

    write_assessment_snapshot(lake, reason="stability")
    write_assessment_snapshot(lake, reason="stability-2")
    chain = verify_snapshot_chain(lake)
    assert chain["ok"] is True, chain


if __name__ == "__main__":
    import argparse
    import re
    from tempfile import TemporaryDirectory

    parser = argparse.ArgumentParser(description="Regenerate golden pipeline stability digests")
    parser.add_argument("--write", action="store_true", required=True)
    parser.parse_args()
    fixture = find_fixture(GOLDEN_COMPANY)
    assert fixture is not None
    with TemporaryDirectory() as directory:
        lake = Path(directory) / "lake"
        _run_at_fixed_time(fixture.raw_path, lake)
        hashes = {rel: hashlib.sha256((lake / rel).read_bytes()).hexdigest() for rel in EXPECTED_SHA256}
    path = Path(__file__)
    path.write_text(
        re.sub(
            r"EXPECTED_SHA256 = \{.*?\n\}",
            "EXPECTED_SHA256 = " + json.dumps(hashes, indent=4, sort_keys=True),
            path.read_text(),
            count=1,
            flags=re.S,
        )
    )
