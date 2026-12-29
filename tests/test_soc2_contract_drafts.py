"""Drafted SOC 2 evidence contracts run through the pipeline without entering the shipped catalog."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from security_lakehouse import mapping_review
from security_lakehouse.ccf_contracts import evidence_contract_inventory
from security_lakehouse.evidence_validity import validity_days
from security_lakehouse.io import read_json, write_jsonl
from security_lakehouse.pipeline import run_pipeline
from security_lakehouse.safeguards import load_safeguards

PACKET = Path(__file__).resolve().parents[1] / "docs/reviews/soc2-contract-drafts.json"


@pytest.fixture(scope="module")
def packet():
    return json.loads(PACKET.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def inventory():
    return {row["safeguard_id"]: row for row in evidence_contract_inventory()["safeguards"]}


def required_types(draft):
    return [item["evidence_type"] for item in draft["evidence"]]


def drafted_requirements(packet):
    return {cid for draft in packet["drafts"] for item in draft["evidence"] for cid in item["requirements"]}


def test_each_draft_answers_exactly_the_reviewed_soc2_requirements_of_its_current_definition(packet, inventory):
    assert len({draft["safeguard_id"] for draft in packet["drafts"]}) == len(packet["drafts"]) == 10
    for draft in packet["drafts"]:
        current = inventory[draft["safeguard_id"]]
        assert draft["definition_digest"] == current["definition_digest"], draft["safeguard_id"]
        assert set(draft["asset_types"]) <= set(current["asset_types"]), draft["safeguard_id"]
        answered = {cid for item in draft["evidence"] for cid in item["requirements"]}
        assert answered == set(current["reviewed_mappings"]["soc2"]), draft["safeguard_id"]
        assert len(set(required_types(draft))) == len(draft["evidence"]) >= 2
        assert all(item["shows"] for item in draft["evidence"])
        assert draft["review_questions"]


def test_drafts_and_deferrals_account_for_every_stranded_soc2_requirement(packet, inventory):
    drafted = {draft["safeguard_id"] for draft in packet["drafts"]}
    deferred = {row["safeguard_id"] for row in packet["deferred"]}
    stranded = {
        sid: {cid for cid in row["reviewed_requirements_without_contract"] if cid.startswith("SOC2-")}
        for sid, row in inventory.items()
    }
    assert not drafted & deferred
    assert drafted | deferred == {sid for sid, ids in stranded.items() if ids}
    assert all(row["reason"] for row in packet["deferred"])
    held_back = set().union(*(stranded[sid] for sid in deferred))
    assert drafted_requirements(packet) == set().union(*stranded.values()) - held_back


def test_drafts_record_no_decision_and_change_no_shipped_definition(packet):
    assert packet["status"] == "draft"
    assert all(draft["decision"] is None for draft in packet["drafts"])
    shipped = {entry["safeguard_id"]: entry for entry in load_safeguards()["safeguards"]}
    assert not any(shipped[draft["safeguard_id"]].get("required_evidence_types") for draft in packet["drafts"])


def records(packet, *, skip=None, status="pass", only=None):
    """Imported raw records: one per drafted evidence type, on one shared asset per asset type."""
    when = datetime.now(UTC).isoformat()
    rows = []
    for draft in packet["drafts"]:
        sid = draft["safeguard_id"]
        (asset_type,) = draft["asset_types"]
        for kind in required_types(draft):
            if kind == (skip or {}).get(sid):
                continue
            outcome = status if only is None or kind == only.get(sid) else "pass"
            rows.append(
                {
                    "event_id": f"{sid}:{kind}",
                    "tenant_id": "audit",
                    "event_time": when,
                    "source": "imported-records",
                    "event_type": kind,
                    "entity": {"asset_id": f"example-{asset_type}", "asset_type": asset_type},
                    "severity": "high" if outcome == "open" else "info",
                    "status": outcome,
                    "controls": ["SOC2-CC6.1"],
                    "safeguard_ids": [sid],
                    "evidence": {"uri": f"fixture://{sid}/{kind}", "collected_at": when},
                }
            )
    return rows


@pytest.fixture
def assess(tmp_path, monkeypatch, packet):
    original = mapping_review.effective_safeguards

    def run(rows, *, adopted=True):
        def effective(*args, **kwargs):
            payload = deepcopy(original(*args, **kwargs))
            by_id = {entry["safeguard_id"]: entry for entry in payload["safeguards"]}
            for draft in packet["drafts"]:
                by_id[draft["safeguard_id"]].update(
                    asset_types=draft["asset_types"], required_evidence_types=required_types(draft)
                )
            return payload

        if adopted:
            monkeypatch.setattr(mapping_review, "effective_safeguards", effective)
        raw = tmp_path / "raw.jsonl"
        write_jsonl(raw, rows)
        run_pipeline(raw, tmp_path / "lake", tenant_id="audit")
        result = read_json(tmp_path / "lake/gold/ccf_assessment.json")
        ids = {draft["safeguard_id"] for draft in packet["drafts"]}
        wanted = drafted_requirements(packet)
        return (
            {row["safeguard_id"]: row["status"] for row in result["safeguards"] if row["safeguard_id"] in ids},
            {row["control_id"]: row["status"] for row in result["requirements"] if row["control_id"] in wanted},
        )

    return run


def test_complete_imported_records_are_evaluable_only_under_the_drafted_contracts(packet, assess):
    safeguards, requirements = assess(records(packet), adopted=False)
    assert set(safeguards.values()) == set(requirements.values()) == {"not_evaluated"}
    safeguards, requirements = assess(records(packet))
    assert set(safeguards.values()) == set(requirements.values()) == {"pass"}


@pytest.mark.parametrize("position", [0, -1])
def test_a_missing_record_never_passes(packet, assess, position):
    skip = {draft["safeguard_id"]: required_types(draft)[position] for draft in packet["drafts"]}
    safeguards, requirements = assess(records(packet, skip=skip))
    assert set(safeguards.values()) == set(requirements.values()) == {"not_evaluated"}


@pytest.mark.parametrize(
    "status,expected", [("open", "fail"), ("not_evaluated", "not_evaluated"), ("observed", "not_evaluated")]
)
def test_one_contrary_or_unevaluated_record_decides_the_result(packet, assess, status, expected):
    only = {draft["safeguard_id"]: required_types(draft)[0] for draft in packet["drafts"]}
    safeguards, requirements = assess(records(packet, status=status, only=only))
    assert set(safeguards.values()) == set(requirements.values()) == {expected}


def test_unrelated_evidence_bound_to_a_drafted_safeguard_never_passes(packet, assess):
    rows = [{**row, "event_type": "vulnerability.finding"} for row in records(packet)]
    safeguards, requirements = assess(rows)
    assert set(safeguards.values()) == set(requirements.values()) == {"not_evaluated"}


def test_each_drafted_record_expires_on_its_own_schedule(packet, assess):
    """Every record is one day inside its limit, then the shortest-lived one passes its limit."""
    limits = {kind: validity_days([kind]) or 1 for draft in packet["drafts"] for kind in required_types(draft)}
    assert {kind for kind, days in limits.items() if days == 1} == {
        "integrity.verification_result",
        "processing.input_validation",
        "processing.output_validation",
        "processing.reconciliation",
        "processing.storage_integrity",
    }
    assert set(limits.values()) == {1, 92, 366}

    def aged(extra):
        rows = records(packet)
        for row in rows:
            days = limits[row["event_type"]]
            when = datetime.now(UTC) - timedelta(days=days) + timedelta(hours=1) - extra
            row["event_time"] = row["evidence"]["collected_at"] = when.isoformat()
        return rows

    assert set(assess(aged(timedelta(0)))[1].values()) == {"pass"}
    safeguards, requirements = assess(aged(timedelta(hours=2)))
    assert set(safeguards.values()) == set(requirements.values()) == {"stale"}


def test_an_observed_asset_without_records_blocks_the_pass(packet, assess):
    rows = records(packet)
    extra = []
    for asset_type in sorted({kind for draft in packet["drafts"] for kind in draft["asset_types"]}):
        extra.append(
            {
                **rows[0],
                "event_id": f"unrecorded:{asset_type}",
                "event_type": "cloud.config",
                "entity": {"asset_id": f"unrecorded-{asset_type}", "asset_type": asset_type},
                "safeguard_ids": [],
            }
        )
    safeguards, requirements = assess(rows + extra)
    assert set(safeguards.values()) == set(requirements.values()) == {"not_evaluated"}
